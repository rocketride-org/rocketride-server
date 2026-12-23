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
// NODE TOOLS — check a custom node in the workspace, and publish it to the user
// =============================================================================

/**
 * The tools that take a custom node from files in `nodes/<developerId>__<name>/` to a component the
 * user's pipelines can name: `create_node` copies a starter there (`nodeTemplates/`), `check_node`
 * reads the folder and runs the upload's rules locally (`nodePackage.ts`), and `publish_node` does the
 * same, zips the folder and uploads it as the node's next version, pointed at the user alone (`@me`).
 * - Three things stop either one: a rule of the upload, a limit of this tool (MAX_FILES, text files only,
 *   no .env file, strict JSON), and what looks like a secret in a file. What a run would likely fail on
 *   (`checkNode.ts`) is advice in the result, because it is read from the text.
 * - Both read through the run's workspace view, unsaved edits included, as `rocketride_client` reads a
 *   `filepath`. The view holds text, so a node here is text files: Python, JSON, SVG, requirements.
 * - `publish_node` packs in `prepare`, so the bytes the user is asked about are the bytes uploaded. It
 *   names its own act; the approval list asks every time (the node's code runs inside the user's runs).
 * - Using the node (a pipeline names its id as `provider`), listing its versions, unpublishing and
 *   deleting are client methods `rocketride_client` already calls; the instructions name them.
 */

import type { RocketRideClient } from 'rocketride';

import { envFileKind } from '../../vfs/envFiles';
import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { AgentTool, AgentToolkit, type ToolStep } from '../tools';
import { PUBLISH_NODE } from './approval';
import { checkNode, report, secretLines } from './checkNode';
import { messageOf, requireClient, textArg, workspacePath, type ClientGetter } from './common';
import { isText } from './filesystem';
import { checkNodeFiles, packNodeFiles, type NodeFacts, type NodeFiles } from './nodePackage';
import { NODE_TEMPLATES } from './nodeTemplates.generated';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Where a version publishes: the user alone. A team or everyone is the user's step, in the Deploy view. */
const TARGET = '@me';

/** Folders that are never part of a node. */
const NOT_NODE_DIRS = new Set(['__pycache__', '.git', 'node_modules', '.venv', '.pytest_cache']);

/** Files that are never part of a node: store markers, bytecode, and the digest an unpacked copy records. */
const SKIP_FILE = /^(\.dirmarker|\.DS_Store|\.rrnode\.sha256|.*\.py[co])$/;

/** The most files a node folder may hold here; the server's zip guard allows more, a hand-written node far fewer. */
const MAX_FILES = 200;

/** The group's instructions, joined into the system prompt when the group is mounted. */
const INSTRUCTIONS = `## Custom nodes

- A custom node is the folder nodes/<developerId>__<name>/ with .rrnode, services.json, __init__.py, IGlobal.py and IInstance.py. Write it with the file tools, run check_node on it, then publish_node. check_node refuses what breaks an upload rule, what these tools can't pack (a file that is not text, a .env file, over ${MAX_FILES} files) and a key in a file; the rest it says is advice: fix what is right, and go on when it misread the code.
- publish_node asks the user first, because the node's code runs inside their pipelines. If they say no, don't retry, ask what they want instead.
- Each publish is a new version, for the user alone. A pipeline uses it by naming the node id as "provider" (for example "acme.echo"); validate the pipeline after publishing.
- A run that is already going keeps the version it started with: stop it and start it again after you publish.
- To take a node away, call rocketride_client with deploy.remove ["<node id>", "@me"]; deploy.versions ["<node id>"] lists its versions and deploy.delete removes one nothing points at.
- If a tool says the organization has no developer id or you lack the node.publish permission, tell the user an org admin must fix that, because you can't.`;

/** What the model reads about `publish_node`. */
const PUBLISH_DESCRIPTION = `Check a custom node folder, pack it and publish it as the node's next version, for the user alone. The user is asked first.

Use it:
- after check_node passes, when the user wants the node usable in their pipelines;
- again after you change the node's files: every call makes a new version.

Don't use it:
- to find out what is wrong with a node: check_node says, and asks nobody;
- to share the node with a team or everyone: that is the user's step;
- again after a refusal, until you've fixed what it names.

Example: publish_node { "folder": "nodes/acme__echo", "message": "First version" } returns "Published acme.echo v1 to you."`;

// =============================================================================
// THE FOLDER
// =============================================================================

/**
 * The node folder a call names: `nodes/acme__echo`, or the bare `acme__echo`.
 *
 * @returns The folder's name under nodes/, which is the node's module.
 * @throws When `folder` is missing or names anything but one folder under nodes/.
 */
export function folderArg(args: Record<string, unknown>): string {
	const raw = textArg(args, 'folder');
	if (!raw) throw new Error('folder is required. Pass the node folder, such as "nodes/acme__echo"; list_workspace shows them.');
	const parts = workspacePath(raw).split('/');
	if (parts[0] === 'nodes') parts.shift();
	if (parts.length !== 1) throw new Error(`'${raw}' is not a node folder. Pass one folder under nodes/, such as "nodes/acme__echo".`);
	return parts[0];
}

/**
 * Reads every file of a node folder from the workspace view.
 *
 * @returns The files by path inside the folder.
 * @throws When the folder is missing or empty, holds a .env or credentials file (never read), a file that is not text, or too many files.
 */
async function readNodeFolder(vfs: IWorkspaceFileSystem, module: string): Promise<NodeFiles> {
	const root = `nodes/${module}`;
	if ((await vfs.stat(root)) !== 'dir') throw new Error(`${root} does not exist. list_workspace shows the node folders.`);
	const paths: string[] = [];
	const walk = async (rel: string): Promise<void> => {
		for (const entry of await vfs.list(rel ? `${root}/${rel}` : root)) {
			const child = rel ? `${rel}/${entry.name}` : entry.name;
			if (entry.type === 'dir') {
				if (!NOT_NODE_DIRS.has(entry.name)) await walk(child);
			} else if (!SKIP_FILE.test(entry.name)) {
				// step: a .env or credentials file is never read or uploaded; the pack stops instead of leaving it out silently
				const kind = envFileKind(`${root}/${child}`);
				if (kind) throw new Error(`${root}/${child} is a ${kind === 'env' ? '.env' : 'credentials'} file: a node never ships one. A node reads its keys from a connection (a credentials block in services.json); delete the file, then call the tool again.`);
				paths.push(child);
			}
		}
	};
	await walk('');
	if (paths.length === 0) throw new Error(`${root} holds no files. Write the node's files first.`);
	if (paths.length > MAX_FILES) throw new Error(`${root} holds ${paths.length} files, over the ${MAX_FILES} a node may hold here. A node is code: move data and model files out of it.`);

	const encoder = new TextEncoder();
	// no prototype, so a file named `__proto__` is packed like any other
	const files: Record<string, Uint8Array> = Object.create(null);
	for (const path of paths) {
		const content = await vfs.read(`${root}/${path}`);
		if (!isText(content)) throw new Error(`${root}/${path} is not a text file, and a node published from here holds text files only. Remove it, or load it at run time.`);
		files[path] = encoder.encode(content);
	}
	return files;
}

/** One line on what a checked node holds. */
function summaryOf(facts: NodeFacts): string {
	const needs = facts.requirements.length ? `; installs ${facts.requirements.join(', ')}` : '; installs nothing';
	return `${facts.files} files, ${(facts.bytes / 1024).toFixed(1)} KB${needs}`;
}

/**
 * What to do about a refusal the server made after the local checks passed: the ones only the server
 * can make. Its own sentence comes first, unchanged.
 */
function serverRefusal(nodeId: string, err: unknown): string {
	const said = messageOf(err);
	const next = /Permission '.*' denied/.test(said) ? "The user lacks the node.publish permission on every team: tell them an org admin must grant it, and don't retry." : /does not compile/.test(said) ? 'Fix that file at the line named, then call publish_node again.' : /is a node the platform provides/.test(said) ? 'Rename the folder and the id in services.json and .rrnode, then call publish_node again.' : /icon .* (holds|sets|is not SVG)/.test(said) ? 'Make the icon a plain drawing: shapes and paths only, no scripts, links, styles or embedded pages.' : /engine refuses the definition|defines no service/.test(said) ? "Fix services.json against a built-in node's definition (getService shows one), then call publish_node again." : 'Nothing was published.';
	return `${nodeId} was not published: ${said}. ${next}`;
}

// =============================================================================
// TOOLKIT
// =============================================================================

/** The node toolkit: check_node only reads; publish_node names its act for the approval list. */
export class NodeToolkit extends AgentToolkit {
	readonly name = 'nodes';
	readonly instructions = INSTRUCTIONS;

	/** Returns the connected client, or null. */
	private readonly client: ClientGetter;
	/** The workspace view the node's files are read from. */
	private readonly vfs: IWorkspaceFileSystem;

	/** Hears each file create_node wrote. */
	private readonly created?: (path: string) => void;
	/** Told just before create_node writes the new node's files. */
	private readonly onScaffold?: () => void;
	/** Reads a file the way read_file does, so the run counts it as read. */
	private readonly page?: (path: string) => Promise<string>;

	/**
	 * Builds the toolkit.
	 *
	 * @param opts - The hooks create_node writes past the file toolkit with, as `AppToolkit` takes them.
	 */
	constructor(client: ClientGetter, vfs: IWorkspaceFileSystem, opts: { created?: (path: string) => void; onScaffold?: () => void; page?: (path: string) => Promise<string> } = {}) {
		super();
		this.client = client;
		this.vfs = vfs;
		this.created = opts.created;
		this.onScaffold = opts.onScaffold;
		this.page = opts.page;
	}

	/** create_node: copies a starter node into nodes/<developerId>__<name>/, renamed. */
	private async create(args: Record<string, unknown>): Promise<string> {
		const developerId = (await requireClient(this.client).developerStatus()).developerId;
		if (!developerId) throw new Error('A node needs a registered developer id, and the organization has none. An org admin must claim one first; tell the user, because you cannot.');
		const starter = textArg(args, 'template');
		if (!Object.hasOwn(NODE_TEMPLATES, starter)) throw new Error(`template must be one of ${Object.keys(NODE_TEMPLATES).join(', ')}.`);
		const template = NODE_TEMPLATES[starter];
		const name = textArg(args, 'name');
		if (!/^[a-z][a-z0-9_]*$/.test(name) || name.includes('__')) throw new Error('name is lowercase letters, digits and single underscores, starting with a letter, such as "leaf_check".');
		const root = `nodes/${developerId}__${name}`;
		if (await this.vfs.stat(root)) throw new Error(`${root} already exists. Edit its files, or pick another name.`);
		const title = JSON.stringify(textArg(args, 'title') || name);
		const shown: string[] = [];
		this.onScaffold?.();
		for (const [file, body] of Object.entries(template)) {
			const renamed = body.replaceAll(`DEV__${starter}`, `${developerId}__${name}`).replaceAll(`DEV.${starter}`, `${developerId}.${name}`);
			const content = file === 'services.json' ? renamed.replace(`"prefix": "${starter}"`, `"prefix": "${name}"`).replace(/"title": "[^"]*"/, () => `"title": ${title}`) : renamed;
			const path = `${root}/${file}`;
			await this.vfs.write(path, content, 'agent');
			this.created?.(path);
			// step: the starter's files are small, so all of them are shown, which is what lets them count as read
			const page = await this.page?.(path).catch(() => null);
			if (page) shown.push(page);
		}
		return `Created ${root} from ${starter}: ${Object.keys(template).join(', ')}. A pipeline names it "provider": "${developerId}.${name}" once it is published. ${starter === 'hf_model' ? 'It needs no edits: publish it, and set task and model in the pipeline.' : `Now change ${root}/IInstance.py, and services.json to match.`}${shown.length ? `\nThese files count as read: edit them, no read_file needed.\n\n${shown.join('\n\n')}` : ''}`;
	}

	/**
	 * Reads and checks a node folder. Only reads.
	 *
	 * @returns What the node is, its files, and the advice on it as text to end a result with ('' when there is none).
	 * @throws When the folder breaks a rule of the upload or a limit of this tool, or a file holds what looks like a secret.
	 */
	private async checked(client: RocketRideClient, module: string): Promise<{ facts: NodeFacts; files: NodeFiles; advice: string }> {
		const files = await readNodeFolder(this.vfs, module);
		const facts = checkNodeFiles(module, files, (await client.developerStatus()).developerId);
		const { sure, possible } = secretLines(files);
		if (sure.length) throw new Error(`In nodes/${module}, ${sure.join(', ')} holds what looks like a key, token or password. Everyone who can use the node could read it. Remove it from the file: read it from a connection with self.server.credentials(...) in IGlobal.beginGlobal (see NODE_SECRETS.md).`);
		return { facts, files, advice: report([...checkNode(facts, files), ...possible]) };
	}

	/** check_node: the local checks, and what the folder would publish as. */
	private async check(args: Record<string, unknown>): Promise<string> {
		const { facts, advice } = await this.checked(requireClient(this.client), folderArg(args));
		return `nodes/${facts.module} ${advice ? 'can be published' : 'passes the local checks'} as ${facts.nodeId} (${summaryOf(facts)}). The server also compiles the Python and checks the icon when you publish.${advice}`;
	}

	/**
	 * publish_node, made ready: reads, checks and packs the folder, and names the act the user is asked about.
	 *
	 * @returns The step: its act and its run, which uploads exactly the bytes packed here.
	 * @throws When an argument is wrong, no client is connected, or the folder breaks a rule.
	 */
	private async preparePublish(args: Record<string, unknown>): Promise<ToolStep> {
		const client = requireClient(this.client);
		const module = folderArg(args);
		const message = textArg(args, 'message');
		if (!message) throw new Error('message is required. Say in a few words what changed; the registry keeps it with the version.');
		const { facts, files, advice } = await this.checked(client, module);
		const data = packNodeFiles(module, files);
		return {
			act: { name: PUBLISH_NODE, params: [facts.nodeId, `nodes/${module}`, TARGET, data.byteLength] },
			run: () => this.publish(client, facts, data, message, advice),
		};
	}

	/**
	 * publish_node's run, once its act is let through.
	 *
	 * @returns The version published, how a pipeline names it, and the advice on it.
	 * @throws When the server refuses the package; the message keeps the server's sentence and says what to do.
	 */
	private async publish(client: RocketRideClient, facts: NodeFacts, data: Uint8Array, message: string, advice: string): Promise<string> {
		const reply = await client.deploy.add({ kind: 'node', data, comment: message, deployTo: TARGET }).catch((err: unknown) => {
			throw new Error(serverRefusal(facts.nodeId, err));
		});
		const version = reply.artifact?.version;
		return `Published ${facts.nodeId}${version ? ` v${version}` : ''} to you (${summaryOf(facts)}). A pipeline uses it as "provider": "${facts.nodeId}"; a run already going keeps its old version until it is restarted.${advice}`;
	}

	tools(): AgentTool[] {
		const folder = { type: 'string', description: 'The node folder, such as "nodes/acme__echo"; list_workspace shows them' };
		return [
			new AgentTool({
				name: 'create_node',
				description: 'Start a custom node from a tested starter, renamed and ready to edit: web_api (text in, text out, calls a web API), image_info (image in, JSON out), make_image (text in, image out), lookup_tool (a tool for an agent), hf_model (runs a Hugging Face model; needs no edits). Read CUSTOM_NODE.md or HF_MODEL.md first.',
				parameters: { type: 'object', properties: { template: { type: 'string', enum: Object.keys(NODE_TEMPLATES) }, name: { type: 'string', description: 'Lowercase, such as "leaf_check"' }, title: { type: 'string', description: 'The name people see' } }, required: ['template', 'name', 'title'], additionalProperties: false },
				execute: (args) => this.create(args),
				// whole, because the files in it count as read
				show: (result) => result,
			}),
			new AgentTool({
				name: 'check_node',
				description: `Check a custom node folder without publishing or asking anyone. It refuses a folder that breaks an upload rule, one these tools can't pack (a file that is not text, a .env file, over ${MAX_FILES} files, JSON with single quotes) and a key, token or password in a file, and says how to fix it; otherwise it returns what the node would publish as, with advice on what would likely break when it runs.`,
				parameters: { type: 'object', properties: { folder }, required: ['folder'], additionalProperties: false },
				execute: (args) => this.check(args),
			}),
			new AgentTool({
				name: 'publish_node',
				description: PUBLISH_DESCRIPTION,
				parameters: {
					type: 'object',
					properties: { folder, message: { type: 'string', description: 'What changed, in a few words; kept with the version' } },
					required: ['folder', 'message'],
					additionalProperties: false,
				},
				prepare: (args) => this.preparePublish(args),
			}),
		];
	}
}
