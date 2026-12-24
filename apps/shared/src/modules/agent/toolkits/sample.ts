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
// SAMPLES — ask_sample opens an upload page beside the app; try_sample tests with what was uploaded
// =============================================================================

/**
 * A job often needs one real file (a picture, a recording) before its hard part can be tested.
 * `ask_sample` starts a small upload pipeline of its own, apart from anything being built, which keeps
 * each file in the user's own node storage; the turn ends with a card that opens its upload page.
 * `try_sample` then sends a kept file to a pipeline this conversation is running, as often as needed.
 * The model never sees the file's bytes, only its name and the pipeline's answer.
 */

import type { PipelineConfig, RocketRideClient } from 'rocketride';

import { AgentTool, AgentToolkit } from '../tools';
import type { NeedsInputRequest } from '../turn';
import { getMediaInfo } from '../../../utils/mediaTypes';
import { clip, redactSecrets, requireClient, textArg, type ClientGetter } from './common';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Where nodes keep files, as the user's own file list shows it: one folder per organization inside. */
const NODE_STORAGE = '.node-storage';
/** The folder of samples inside node storage: one folder per conversation inside. */
const SAMPLES = 'agent-samples';
/** The largest sample sent: what one fsReadMany call returns. */
const MAX_BYTES = 32 * 1024 * 1024;
/** The longest answer the model is shown. */
const MAX_ANSWER = 6000;
/** What a cut answer says to do about it. */
const ANSWER_HINT = 'have the pipeline answer with less to read the rest';
/** An upload page nobody uses stops by itself after this many seconds. */
const IDLE_SECONDS = 900;

const LANES = ['image', 'audio', 'video'] as const;

const INSTRUCTIONS = `## Real samples

- When the result depends on what the user's pictures, recordings or videos look like, build a first working version on test data you make, then call ask_sample. It opens an upload page that is not part of their app, so never add its pipeline, or a sample upload screen, to what you build.
- When they reply, call try_sample with no file to list what they uploaded, then with a file and the token of your running pipeline. Fix what is wrong and try the same file again.
- If they have no sample, go on without one and say the result is untested on real files.`;

/** A conversation's own folder name, and its upload pipeline's id. */
function keyOf(conversationId: string): string {
	return conversationId.replace(/[^A-Za-z0-9-]/g, '').slice(0, 40) || 'chat';
}

/** Every folder of samples the user has, one per conversation; nothing outside agent-samples/ is ever listed. */
async function sampleFolders(client: RocketRideClient): Promise<Array<{ key: string; path: string }>> {
	const folders: Array<{ key: string; path: string }> = [];
	for (const org of (await client.fsListDir(NODE_STORAGE)).entries) {
		if (org.type !== 'dir') continue;
		// a server with no organizations keeps the samples at the top of node storage
		const root = org.name === SAMPLES ? `${NODE_STORAGE}/${SAMPLES}` : `${NODE_STORAGE}/${org.name}/${SAMPLES}`;
		// an org nobody uploaded a sample in has no such folder
		const listed = await client.fsListDir(root).catch(() => ({ entries: [] }));
		for (const entry of listed.entries) if (entry.type === 'dir') folders.push({ key: entry.name, path: `${root}/${entry.name}` });
	}
	return folders;
}

/** Deletes one conversation's samples, when the conversation is deleted. */
export async function deleteSamples(client: RocketRideClient, conversationId: string): Promise<void> {
	for (const { key, path } of await sampleFolders(client)) if (key === keyOf(conversationId)) await client.fsRmdir(path, true);
}

/** The upload pipeline: a dropper page, and a store that keeps each file. */
function uploadPipeline(conversation: string): PipelineConfig {
	return {
		schema: 2,
		project_id: `agent-sample-${conversation}`,
		name: 'Sample upload',
		source: 'dropper_1',
		components: [
			{ id: 'dropper_1', provider: 'rocketride.dropper', config: { hideForm: true, mode: 'Source', type: 'rocketride.dropper' } },
			{ id: 'parse_1', provider: 'rocketride.parse', config: {}, input: [{ lane: 'tags', from: 'dropper_1' }] },
			{ id: 'filestore_1', provider: 'rocketride.filestore', config: { targetDir: `${SAMPLES}/${conversation}`, onConflict: 'unique' }, input: LANES.map((lane) => ({ lane, from: 'parse_1' })) },
			{ id: 'response_1', provider: 'rocketride.response_json', config: { laneName: 'json' }, input: [{ lane: 'json', from: 'filestore_1' }] },
		],
	};
}

// =============================================================================
// TOOLKIT
// =============================================================================

/** ask_sample and try_sample: a real file from the user, tested against a pipeline this chat runs. */
export class SampleToolkit extends AgentToolkit {
	readonly name = 'samples';
	readonly instructions = INSTRUCTIONS;

	/**
	 * @param client - The turn's own client, whose approvals each run start and send pass.
	 * @param storage - The host's client, which the approvals keep from the model: used only on agent-samples/
	 *   (every path is built here, a file name only ever picked from this chat's list) and to stop the upload page.
	 * @param conversationId - The conversation, whose samples are kept apart from any other's.
	 * @param ask - Ends the turn on the request, as ask_user does; throws when the turn already asked.
	 * @param owns - Whether a token is a run this conversation started: a sample is sent to no other run.
	 * @param hide - Hides the values the run's file tools hid, before the answer is cut.
	 */
	constructor(private readonly client: ClientGetter, private readonly storage: ClientGetter, private readonly conversationId: string, private readonly ask: (request: NeedsInputRequest) => void, private readonly owns: (token: string) => boolean = () => true, private readonly hide = (text: string): string => text) {
		super();
	}

	tools(): AgentTool[] {
		return [
			new AgentTool({
				name: 'ask_sample',
				description: 'Open an upload page for a real sample (picture, recording or video) and end the turn. The page is separate from what you are building. The files are kept in the user\'s own storage for try_sample.',
				parameters: { type: 'object', properties: { question: { type: 'string', description: 'Which file you need and what you will check with it, in a sentence or two' } }, required: ['question'], additionalProperties: false },
				execute: (args) => this.askSample(args),
			}),
			new AgentTool({
				name: 'try_sample',
				description: "List the samples the user uploaded in this chat, or send one to a pipeline you are running and return its answer.",
				parameters: { type: 'object', properties: { file: { type: 'string', description: 'A file name from the list; leave out to list them' }, token: { type: 'string', description: 'The token use gave for the running pipeline' } }, additionalProperties: false },
				prepare: async (args) => {
					const file = textArg(args, 'file');
					if (!file) return { run: () => this.list() };
					const token = textArg(args, 'token');
					if (!token) throw new Error('Pass token: the token use gave for the running pipeline.');
					if (!this.owns(token)) throw new Error('That token is not a run you started in this chat. Start the pipeline with use, and pass the token it returns.');
					return { act: { name: 'send', params: [token, file] }, run: () => this.send(token, file) };
				},
			}),
		];
	}

	private get key(): string {
		return keyOf(this.conversationId);
	}

	/** Starts the upload page's run and ends the turn on a card that opens it. */
	private async askSample(args: Record<string, unknown>): Promise<string> {
		const question = textArg(args, 'question');
		if (!question) throw new Error('Pass question: which file you need and why.');
		const client = requireClient(this.client);
		const run = (await client.use({ pipeline: uploadPipeline(this.key), useExisting: true, ttl: IDLE_SECONDS })) as { address?: string };
		if (!run.address) throw new Error('The upload page has no address. Go on without a sample.');
		this.ask({ id: crypto.randomUUID().slice(0, 8), kind: 'sample', question, address: run.address, node: 'dropper_1' });
		return 'Opened an upload page and asked the user. The turn ends here; their reply comes as the next message.';
	}

	/** This chat's samples: file name to its path in the user's storage. */
	private async files(client: RocketRideClient): Promise<Map<string, string>> {
		const found = new Map<string, string>();
		for (const { key, path } of await sampleFolders(client)) {
			if (key !== this.key) continue;
			for (const entry of (await client.fsListDir(path)).entries) if (entry.type === 'file') found.set(entry.name, `${path}/${entry.name}`);
		}
		return found;
	}

	/** Names this chat's samples, and stops the upload page once it has done its work. */
	private async list(): Promise<string> {
		const client = requireClient(this.storage);
		const names = [...(await this.files(client)).keys()];
		// step: the files are kept, so the upload page has done its work and gives its run slot back
		if (names.length) await client.getTaskToken({ projectId: `agent-sample-${this.key}`, source: 'dropper_1' }).then((token) => client.terminate(token)).catch(() => undefined);
		return names.length ? `Samples: ${names.join(', ')}` : 'No samples uploaded in this chat. If the user says they uploaded one, the upload page had closed: call ask_sample again. Otherwise go on without one, and say so.';
	}

	/** Sends one of this chat's samples to a run and returns its answer, cut to MAX_ANSWER. */
	private async send(token: string, file: string): Promise<string> {
		const client = requireClient(this.client);
		const storage = requireClient(this.storage);
		const files = await this.files(storage);
		const path = files.get(file);
		if (!path) throw new Error(`No sample named ${file}. Uploaded: ${[...files.keys()].join(', ') || 'none'}.`);
		// step: the size is asked first, so a file too large is never downloaded
		if (((await storage.fsStat(path)).size ?? 0) > MAX_BYTES) throw new Error(`${file} is over 32 MB; ask for a shorter or smaller one.`);
		const [read] = await storage.fsReadMany([path]);
		if (!read?.ok || !read.data) throw new Error(`${file} could not be read: ${read?.error ?? 'no data'}.`);
		// a type the media table does not know is sent as bytes, never as text
		const { category, mime } = getMediaInfo(file);
		const answer = await client.send(token, read.data, { name: file }, category === 'text' ? 'application/octet-stream' : mime);
		// the order a rocketride_client result takes: secret-named fields, hidden values and key shapes go before the cut, which would leave half a key no pattern matches
		return clip(this.hide(JSON.stringify(redactSecrets(answer, this.hide)) ?? 'null'), ANSWER_HINT, MAX_ANSWER);
	}
}
