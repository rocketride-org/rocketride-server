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
// MEDIA — generate an image, an audio clip or a video on a media node's pipeline
// =============================================================================


/**
 * `generate_media` makes an image, an audio clip or a video from a description. The Rocket Builder is
 * itself the agent, so it does the routing: a call runs the published pipeline of the media node the user
 * chose for the kind (modelEngine.ts mediaFor, sendMedia), whatever model the turn runs on.
 *
 * What lives here is what the agent decides:
 * - the tool, offered whether or not a kind is set up. A kind the user has not set up (no model chosen in
 *   their media settings, the model menu's Disabled) or whose node cannot run for them now generates nothing
 *   and spends nothing: the call ends the turn with a request (kind `media`), and the chat opens the model
 *   panel on that kind. The user's choice there carries the turn on; a kind they leave off is refused, and
 *   never asked again, for the rest of the turn their reply starts
 * - the arguments: the kind, the description (refused when it holds what looks like a key, before anything
 *   is asked or sent), and a model only when the user named one
 * - the act, `generate_media` on `[what, node title, model, description, connection line or null]`: a
 *   generation spends the user's provider credit and writes a file, so it asks unless granted (approval.ts),
 *   and past GENERATIONS_UNASKED_PER_TURN generations in one turn it asks even under Auto or the grant (the count
 *   takes in requests into a run that may make media, too); a model the call names runs only on the node the
 *   person chose for the kind (mediaFor)
 * - the node's status events, shown as the turn's progress while it generates, and the run's stop, which
 *   cancels the call and the node's generation with it
 * - what goes back: the model reads each item's stored path and type and a one-line note; the chat shows
 *   the item from its path (the shell's media control, by the row's items). No bytes reach the model, the
 *   conversation, the saved session or a tool result, and this tool returns no link: the question asks for a
 *   stored file, and only the path and the type are kept of what the node answered. The model can get a
 *   one-hour link to a generated file by asking file_url (filesystem.ts) with that path, and that link then
 *   is in its context and the transcript; file_url links nothing but files under the caller's own .tmp.
 */

import type { Answer, MediaItem, RocketRideClient } from 'rocketride';

import { MEDIA_KINDS, MEDIA_MODEL_NOUNS, MEDIA_NOUNS, MEDIA_TITLES, mediaReady, type MediaKind, type MediaOffer, type MediaSettings } from '../model';
import { makesMedia, mediaFor, sendMedia, type MediaTarget } from '../modelEngine';
import { AgentTool, AgentToolkit, RefusedError, type ToolStep } from '../tools';
import type { NeedsInputRequest } from '../turn';
import { brief, findSecrets, isJsonObject, textArg, type ClientGetter } from './common';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The tool's name, and the act the approval list rates (one rule and one grant for every kind). */
export const GENERATE_MEDIA_TOOL = 'generate_media';

/** The key of the chat row a generated item is shown in. A keyed row is a result row: the conversation's history leaves it out. */
export const MEDIA_ROW = 'media';

/** The longest a generation runs before the loop reports it late: Replicate's own job limit, the longest a provider states (30 minutes). */
export const GENERATE_MEDIA_TIMEOUT_MS = 30 * 60_000;

/**
 * The most generations Auto or the media grant lets through with no card in one turn (one run's approvals), one
 * count for all of them: generate_media calls, requests (chat, send, tool, a submit by token) into a run whose
 * pipeline may make media, and submits that start such a pipeline with data (approval.ts MEDIA_CAP). Past it each
 * asks, so text the model read cannot spend the person's credit without end. It counts calls, not items: one call
 * can return several items (a provider may answer one question with more than one image), and how many it returns
 * is not known before it runs.
 */
export const GENERATIONS_UNASKED_PER_TURN = 4;

/** The type of a media node's status events (the media nodes' base: `STATUS_EVENT` in packages/ai/src/ai/common/media/job.py). */
const MEDIA_STATUS_EVENT = 'media_status';

/** Everything generate_media says to the model. */
const WORDS = {
	instructions: `## Generating media

- generate_media makes an image, an audio clip (speech) or a video from a description, on the node and model the user chose for that kind. A kind may not be set up yet: the call then asks the user to choose a model for it and ends the turn; once they choose, call it again. If they leave the kind off, carry on without it.
- It spends the user's provider credit and asks first unless they always allow it: call it only when the user asks for media, once per item. Never put a key, password or token in description.
- You get back the item's stored path and type, not its content: you cannot see or hear it. Pass model only when the user names one.`,

	description: `Generate an image, an audio clip or a video from a text description, on the node and model the user chose for that kind; a kind not set up asks the user to choose one and ends the turn. The item is stored under .tmp and shown to the user in the chat. Returns {"items": [{"kind", "path", "mimeType"}], "note"}: the stored file's path and type, never its content.`,

	params: {
		kind: 'What to make: image, audio (speech) or video.',
		description: 'In words: what the image shows, the exact words to speak, or what happens in the video.',
		model: "The model's id, only when the user names one. Leave it out to use the user's pick.",
	},

	kindWrong: (kind: string): string => `kind must be one of ${MEDIA_KINDS.join(', ')}${kind ? `, not ${kind}` : ''}.`,
	/** The request's question: the chat's answer row, the card and the line in the model panel. */
	needs: (kind: MediaKind): string => `Rocket needs ${MEDIA_MODEL_NOUNS[kind]} to make this. Choose one, or leave ${MEDIA_TITLES[kind]} off.`,
	asked: (kind: MediaKind): string => `Asked the user to choose ${MEDIA_MODEL_NOUNS[kind]}: nothing was generated. The turn ends here; their reply comes as the next message, and once they choose one, call generate_media again.`,
	leftOff: (kind: MediaKind): string => `The user left ${kind} generation off; do not ask again in this turn. Carry on without it.`,
	descriptionMissing: 'description is required: say in words what the item shows or says.',
	secret: (kind: string): string => `generate_media refused: the description holds what looks like a key (${kind}). It is sent to the provider and kept with the item, so a key must never be in it. Describe the item without it.`,
	nothingStored: (node: string, what: string): string => `${node} answered with no stored file of ${what}. Tell the user it gave nothing to show.`,
	row: (node: string, path: string): string => `Generated with ${node}: ${path}`,
	made: (what: string, node: string, model: string, said: string): string => `Made ${what} with ${node} (${model}). It is shown to the user in the chat; you cannot see or hear it.${said ? ` The node also said: "${said}"` : ''}`,
} as const;

/** The tool's parameters: the kind (every kind, set up or not), what to make, and a model only when the user names one. */
const PARAMETERS = {
	type: 'object',
	properties: {
		kind: { type: 'string', enum: [...MEDIA_KINDS], description: WORDS.params.kind },
		description: { type: 'string', description: WORDS.params.description },
		model: { type: 'string', description: WORDS.params.model },
	},
	required: ['kind', 'description'],
	additionalProperties: false,
};

// =============================================================================
// TOOLKIT
// =============================================================================

/** What one run's generate_media needs beside the client. */
export interface MediaToolkitOptions {
	/** The run's stop: it cancels a generation under way. */
	readonly signal: AbortSignal;
	/** The person's media settings as the turn started: each kind's node and model; a kind with none is off, and a call for it asks. */
	readonly settings: MediaSettings;
	/** The kinds the person left off in answer to this turn's message: a call for one is refused, and never asks again. */
	readonly leftOff: readonly MediaKind[];
	/** Ends the turn with a request (ask_user's hold), as a kind that is not set up does: the chat asks for a model. */
	readonly ask: (request: NeedsInputRequest) => void;
	/** Shows one line of a generation's progress while it runs. */
	readonly progress: (text: string) => void;
	/** Shows a generated item in the chat, with the row's plain text. */
	readonly shown: (item: MediaItem, text: string) => void;
}

/**
 * generate_media for one run. It calls the kind's media node's pipeline with the host's own client, as the
 * turn's model calls its provider's: the approval list rates the act before the run starts, and the checked
 * client the other toolkits get holds no pass for a call by pipeline name.
 */
export class MediaToolkit extends AgentToolkit {
	readonly name = 'media';
	readonly instructions = WORDS.instructions;

	/**
	 * Builds the toolkit for one run.
	 *
	 * @param client - The connected client.
	 * @param o - The run's stop, the person's media settings, the kinds they left off, how to ask, and where progress and items are shown.
	 */
	constructor(
		private readonly client: ClientGetter,
		private readonly o: MediaToolkitOptions
	) {
		super();
	}

	/** The one tool, for every kind, set up or not: a call for a kind that is not asks the person to choose a model. */
	tools(): AgentTool[] {
		return [
			new AgentTool({
				name: GENERATE_MEDIA_TOOL,
				description: WORDS.description,
				parameters: PARAMETERS,
				// the result is one short line by construction, so the model reads it whole, the path included, rather than a summary of its fields
				show: (result) => result,
				prepare: (args) => this.prepare(args),
			}),
		];
	}

	/**
	 * Gets one call ready: checks the kind, refuses a kind the person left off in answer to this turn's message,
	 * checks the description and refuses one that holds a key, and finds the node and model the generation runs
	 * on. A kind with no usable choice, or whose node cannot run for the person now, generates nothing and spends
	 * nothing: its step, which no approval rates, ends the turn asking the person to choose. Only reads.
	 *
	 * @returns The step: its act and its run, or the ask.
	 * @throws With the fix, for a wrong kind or no description; leftOff for a kind the person left off; a
	 *   RefusedError for a key in the description; mediaFor's refusal when the engine has no node of the kind.
	 */
	private async prepare(args: Record<string, unknown>): Promise<ToolStep> {
		const kind = kindArg(args);
		if (this.o.leftOff.includes(kind)) throw new RefusedError(WORDS.leftOff(kind));
		const description = textArg(args, 'description');
		if (!description) throw new Error(WORDS.descriptionMissing);
		// step: the description goes to the provider and is kept with the item, so a key never leaves in it
		const [secret] = findSecrets(description);
		if (secret) throw new RefusedError(WORDS.secret(secret.kind));
		const target = await mediaFor(this.client, kind, this.o.settings[kind], textArg(args, 'model'));
		if (!target || !mediaReady(target.offer)) return { run: async () => this.askFor(kind) };
		const { offer, model } = target;
		const connection = offer.credentialType === undefined ? null : offer.connectionText;
		return {
			act: { name: GENERATE_MEDIA_TOOL, params: [MEDIA_NOUNS[kind], offer.title, modelTitle(offer, model), description, connection] },
			run: () => this.run(kind, target, description),
		};
	}


	/**
	 * Ends the turn asking the person to choose a model for the kind: the chat opens the model panel on it.
	 *
	 * @returns What the model reads: nothing was generated, and what to do once they choose.
	 * @throws ask_user's refusal when the run already asked something this turn.
	 */
	private askFor(kind: MediaKind): string {
		this.o.ask({ id: crypto.randomUUID().slice(0, 8), kind: 'media', question: WORDS.needs(kind), media: kind });
		return WORDS.asked(kind);
	}

	/**
	 * Generates the item once its act is let through: shows the node's status as progress, shows each
	 * stored item in the chat, and says what was made.
	 *
	 * @returns One JSON line: each item's kind, stored path and type, and a note.
	 * @throws sendMedia's failure, or nothingStored when the node answered no stored file.
	 */
	private async run(kind: MediaKind, target: MediaTarget, description: string): Promise<string> {
		const { offer, model } = target;
		let shownStatus = '';
		const onSSE = async (type: string, data: Record<string, unknown>): Promise<void> => {
			if (type !== MEDIA_STATUS_EVENT) return;
			// step: a node sends its status at an interval; a line shows only when the status or the step moves, so a long wait is one line
			const status = `${String(data.status)}:${String(data.step)}`;
			const message = typeof data.message === 'string' ? brief(data.message) : '';
			if (!message || status === shownStatus) return;
			shownStatus = status;
			this.o.progress(message);
		};
		const answer = await sendMedia(this.client, target, description, { onSSE, signal: this.o.signal });
		const items = storedItems(answer);
		if (items.length === 0) throw new Error(WORDS.nothingStored(offer.title, MEDIA_NOUNS[kind]));
		// step: a call the stop cut loose shows nothing: the turn it belonged to has ended
		if (!this.o.signal.aborted) for (const item of items) this.o.shown(item, WORDS.row(offer.title, item.value.path ?? ''));
		const what = items.length === 1 ? MEDIA_NOUNS[kind] : `${items.length} items`;
		const note = WORDS.made(what, offer.title, modelTitle(offer, model), brief(answer.getText()));
		return JSON.stringify({ items: items.map((item) => ({ kind: item.type, path: item.value.path, mimeType: item.value.mimeType })), note });
	}
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A pipeline as the client sends it: every `{ "pipeline": { ... } }` wrapper taken off. The agent's read of a
 * file takes one off (common.ts unwrap) and the client's send another, so a file wrapped twice still runs; this
 * takes off all of them, so what is read here is never less than what runs.
 *
 * @param pipeline - The pipeline as a run call carries it.
 */
export function sentPipeline(pipeline: unknown): unknown {
	let at = pipeline;
	while (isJsonObject(at) && isJsonObject(at.pipeline)) at = at.pipeline;
	return at;
}

/**
 * The media nodes a pipeline holds, by title, in its order: each component whose node may make media that costs,
 * as its entry in the engine's services list declares (modelEngine.ts makesMedia), that the list has no entry for,
 * or that a developer uploaded outside RocketRide's own namespace, whatever it declares. A tool_pipe's inline
 * sub-pipeline is wired on the same canvas, so its nodes are among the components; nothing outside the document is
 * read. A pipeline with no component holds none, and the list is not read for it.
 *
 * @param pipeline - The pipeline as a run call carries it; read as the client sends it (sentPipeline).
 * @throws When the services list cannot be read.
 */
export async function readPipelineMedia(client: Pick<RocketRideClient, 'getServices'>, pipeline: unknown): Promise<string[]> {
	const sent = sentPipeline(pipeline);
	const components = isJsonObject(sent) && Array.isArray(sent.components) ? sent.components.filter(isJsonObject) : [];
	if (components.length === 0) return [];
	const { services } = await client.getServices();
	return components.flatMap((component) => {
		if (typeof component.provider !== 'string') return [];
		const summary = Object.hasOwn(services, component.provider) ? services[component.provider] : undefined;
		return makesMedia(component.provider, summary) ? [summary?.title || component.provider] : [];
	});
}

/**
 * The kind argument.
 *
 * @throws kindWrong for anything but a media kind.
 */
function kindArg(args: Record<string, unknown>): MediaKind {
	const raw = textArg(args, 'kind');
	const kind = MEDIA_KINDS.find((known) => known === raw);
	if (!kind) throw new Error(WORDS.kindWrong(raw));
	return kind;
}

/** A model as its node's `model` field titles it, else its id. */
function modelTitle(offer: MediaOffer, model: string): string {
	if (offer.models.kind !== 'listed') return model;
	return [...offer.models.offers, ...offer.models.retired].find((listed) => listed.model === model)?.title ?? model;
}

/**
 * The answer's media items that are stored files, each as its type and path alone: an item's link and its
 * query, and any bytes it carries inline, are left behind, so nothing past this point can show them.
 */
function storedItems(answer: Answer): MediaItem[] {
	return answer.media().flatMap((item): MediaItem[] => (item.value.path ? [{ ...item, value: { mimeType: item.value.mimeType, path: item.value.path } }] : []));
}
