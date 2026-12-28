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

import { Doc } from './Doc.js';
import { DocFilter } from './DocFilter.js';
import type { PIPELINE_RESULT } from '../types/data.js';
// Type-only, so erased from the output: no runtime cycle with client.ts, which imports this file
import type { UploadSource } from '../client.js';
import { checkLocalFile } from '../tmpFiles.js';

/**
 * A tool the model may call (conversation in `messages` or `history`). `name` is yours and may contain
 * dots; the engine maps it to a name the provider accepts and maps calls back.
 */
export interface Tool {
	name: string;
	description?: string;
	/** JSON Schema with `type: 'object'` at the top. Defaults to an object with no properties. */
	inputSchema?: Record<string, unknown>;
}

/** Plain text inside a message. */
export interface TextBlock {
	type: 'text';
	text: string;
}

/**
 * A call the model asked for. Answer it with a ToolResultBlock carrying the same `id`.
 * `args` is the raw string when the provider's arguments were not valid JSON.
 */
export interface ToolCallBlock {
	type: 'tool_call';
	id: string;
	name: string;
	args: Record<string, unknown> | string;
}

/** The result of one tool call, sent back in the next user message. */
export interface ToolResultBlock {
	type: 'tool_result';
	callId: string;
	content: string;
	isError?: boolean;
}

/** Model reasoning the provider needs back. `text` is for display; keep `state` unchanged. */
export interface ReasoningBlock {
	type: 'reasoning';
	text?: string;
	state?: unknown;
}

/** A user turn: text, and the results of the calls in the assistant turn before it. */
export interface UserMessage {
	role: 'user';
	content: string | Array<TextBlock | ToolResultBlock>;
}

/**
 * A content block of an assistant turn of a type this version does not know. Kept as it came, every
 * field, so the message sent back with `addMessage` does not lose it (the Python SDK keeps it alike);
 * `items()` gives it as an UnknownItem of type `block` holding the block, and `getText()` and
 * `toolCalls` skip it.
 */
export interface UnknownBlock {
	type: string;
	[key: string]: unknown;
}

/**
 * A model turn: text, tool calls and reasoning. Append it to `Question.messages` as is. A block of a
 * type this version does not know is kept as an UnknownBlock, so the turn goes back as it came.
 * Because of that open member TypeScript cannot narrow a block on `type` alone: use the checks
 * (`isTextBlock(block)`, `isToolCallBlock(block)`, `isReasoningBlock(block)`).
 */
export interface AssistantMessage {
	role: 'assistant';
	content: string | Array<TextBlock | ToolCallBlock | ReasoningBlock | UnknownBlock>;
}

/** True for a text block. */
export function isTextBlock(block: { type: string }): block is TextBlock {
	return block.type === 'text';
}

/** True for a tool call block. */
export function isToolCallBlock(block: { type: string }): block is ToolCallBlock {
	return block.type === 'tool_call';
}

/** True for a reasoning block. */
export function isReasoningBlock(block: { type: string }): block is ReasoningBlock {
	return block.type === 'reasoning';
}

/** One turn of a turn-mode conversation. */
export type Message = UserMessage | AssistantMessage;

/**
 * Why the model stopped. The five named here are today's; a newer server may add one, and a client
 * keeps a reason it does not know as it came (an addition stays within protocol 2), so compare
 * with the values named, never switch on them as the only ones. `string & {}` keeps the names
 * offered by the editor while any other string is taken.
 */
export type StopReason = 'end_turn' | 'tool_use' | 'max_tokens' | 'stop_sequence' | 'refusal' | (string & {});

/**
 * How generated media comes back: stored in the caller's file storage (`download`, the
 * default) or as base64 in the answer (`inline`, honoured only under 16 MiB).
 */
export type MediaReturn = 'download' | 'inline';

/** Read a media return preference, or throw. */
function readMediaReturn(value: unknown): MediaReturn | undefined {
	if (value === undefined || value === null) {
		return undefined;
	}
	if (value !== 'download' && value !== 'inline') {
		throw new Error(`invalid mediaReturn: ${JSON.stringify(value)} (expected 'download' or 'inline')`);
	}
	return value;
}

/**
 * Why a turn produced no message. `tools_unsupported` and `invalid_request` are decided
 * before any provider call. `invalid_request` means two tool names become the same provider
 * name, or a node changed the Question so it breaks a turn rule: fix it, do not retry.
 * A Question sent with a broken turn rule is refused when the engine reads it.
 * `provider_error` is a call the provider failed or refused: a refused key, a rate
 * limit, a model it lacks, an outage. Where the node knows the cause, `message` is the
 * node's own sentence for it, naming where to fix it; otherwise only the exception type.
 * Never the provider's own words: they are in the engine log.
 * A value the node's connection does not allow (a model it does not list) is an
 * `invalid_request` whose `reason` is `not_allowed`: it is refused before any provider
 * call, and `message` is the server's sentence naming the connection.
 *
 * `code` and `reason` take any string beside the values named: a newer server may add a code or a
 * reason, and a client keeps one it does not know as it came (an addition stays within protocol 2).
 * Treat an unknown code as a failure, as any error is.
 */
export interface AnswerError {
	code: 'tools_unsupported' | 'invalid_request' | 'provider_error' | (string & {});
	message: string;
	/** Why, where the code alone does not say: `not_allowed` for a value the connection does not allow. */
	reason?: 'not_allowed' | (string & {});
}

// ---------------------------------------------------------------------------
// Items: the content of an Answer, of a Question and of a history entry.
// Every item is `{ type, value }` on the wire; the names are the same in the Python SDK.
// ---------------------------------------------------------------------------

/**
 * An image, audio or video file inside an item.
 *
 * `path` is in the caller's file storage and is permanent. `url` is a signed HTTP GET link to
 * the same file; it expires at `urlExpires`, so anything that stores an item keeps the path.
 * `data` is the bytes as base64, when the item is sent or returned inline. An item has at least
 * one of `path`, `url`, `data` and `file`.
 */
export interface MediaValue {
	mimeType: string;
	/** In the caller's file storage. Permanent. */
	path?: string;
	/** A signed HTTP GET link to the same file. Expires. */
	url?: string;
	/** When `url` expires (ISO 8601). */
	urlExpires?: string;
	/** The bytes as base64, when sent or returned inline. */
	data?: string;
	/**
	 * A local file not uploaded yet: a `Blob` or `File`, bytes, or a stream of bytes (in Node, a
	 * file is `fs.createReadStream(path)`). Never a string: a string is never read as a local path,
	 * so an item forwarded from someone else's JSON cannot name a file on this machine; `addItem`,
	 * `setItems` and `chat()` refuse one. `chat()` uploads it to the caller's `.tmp/` and replaces
	 * the value with `{ mimeType, path }` before anything is sent. Never on the wire: `toDict()`
	 * leaves it out, and an item read from its wire form (`parseItem`, `fromDict`, `fromEntry`)
	 * has none. `addItem` and `setItems` keep it.
	 */
	file?: Exclude<UploadSource, string>;
}

/**
 * A call the model asked for. Answer it with a toolResult item whose `callId` is this `id`.
 * `args` is the raw string when the provider's arguments were not valid JSON.
 */
export interface ToolCallValue {
	id: string;
	name: string;
	args: Record<string, unknown> | string;
}

/** The result of one tool call, sent back in the next user history entry. */
export interface ToolResultValue {
	callId: string;
	content: string;
	/** True when the tool failed. Read back as `false` when absent. */
	isError?: boolean;
}

/** Model reasoning. `text` is for display; keep `state` unchanged when sending it back. */
export interface ReasoningValue {
	text?: string;
	state?: unknown;
}

/** Text. */
export interface TextItem {
	type: 'text';
	value: string;
}

/** A JSON object or list: the answer to a Question with `expectJson`. */
export interface JsonItem {
	type: 'json';
	value: Record<string, unknown> | unknown[];
}

/** An image. */
export interface ImageItem {
	type: 'image';
	value: MediaValue;
}

/** An audio clip. */
export interface AudioItem {
	type: 'audio';
	value: MediaValue;
}

/** A video. */
export interface VideoItem {
	type: 'video';
	value: MediaValue;
}

/** A tool call the model made. */
export interface ToolCallItem {
	type: 'toolCall';
	value: ToolCallValue;
}

/** The result of a tool call, sent back to the model. */
export interface ToolResultItem {
	type: 'toolResult';
	value: ToolResultValue;
}

/** The model's reasoning. */
export interface ReasoningItem {
	type: 'reasoning';
	value: ReasoningValue;
}

/**
 * An item of a type this version does not know. Kept as it came, so an Answer passed on does
 * not lose it; `getText()`, `getJson()`, `media()` and `toolCalls` skip it.
 */
export interface UnknownItem {
	type: string;
	value: unknown;
}

/** An item of a type this version knows. */
export type KnownItem = TextItem | JsonItem | ImageItem | AudioItem | VideoItem | ToolCallItem | ToolResultItem | ReasoningItem;

/** An image, audio or video item. */
export type MediaItem = ImageItem | AudioItem | VideoItem;

/**
 * One piece of content. Because of the open `UnknownItem` member TypeScript cannot narrow on
 * `type` alone: use the checks (`isTextItem(item)`, `isImageItem(item)`, ...).
 */
export type Item = KnownItem | UnknownItem;

/** The item types this version knows. */
export const ITEM_TYPES = ['text', 'json', 'image', 'audio', 'video', 'toolCall', 'toolResult', 'reasoning'] as const;

/** True for a text item. */
export function isTextItem(item: Item): item is TextItem {
	return item.type === 'text';
}

/** True for a JSON item. */
export function isJsonItem(item: Item): item is JsonItem {
	return item.type === 'json';
}

/** True for an image item. */
export function isImageItem(item: Item): item is ImageItem {
	return item.type === 'image';
}

/** True for an audio item. */
export function isAudioItem(item: Item): item is AudioItem {
	return item.type === 'audio';
}

/** True for a video item. */
export function isVideoItem(item: Item): item is VideoItem {
	return item.type === 'video';
}

/** True for an image, audio or video item. */
export function isMediaItem(item: Item): item is MediaItem {
	return item.type === 'image' || item.type === 'audio' || item.type === 'video';
}

/** True for a tool call item. */
export function isToolCallItem(item: Item): item is ToolCallItem {
	return item.type === 'toolCall';
}

/** True for a tool result item. */
export function isToolResultItem(item: Item): item is ToolResultItem {
	return item.type === 'toolResult';
}

/** True for a reasoning item. */
export function isReasoningItem(item: Item): item is ReasoningItem {
	return item.type === 'reasoning';
}

/** True for an item of a type this version knows; false for an UnknownItem. */
export function isKnownItem(item: Item): item is KnownItem {
	return (ITEM_TYPES as readonly string[]).includes(item.type);
}

/** True for a JSON object (not null, not a list). */
function isPlainObject(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** The error for a malformed item of a known type. */
function itemError(type: string, detail: string): Error {
	return new Error(`invalid ${type} item: ${detail}`);
}

/** Read a non-empty string field of an item's value, or throw. */
function requireText(type: string, value: Record<string, unknown>, key: string): string {
	const field = value[key];
	if (typeof field !== 'string' || field.length === 0) {
		throw itemError(type, `${key} must be a non-empty string`);
	}
	return field;
}

/**
 * Read the value of an image, audio or video item, keeping only the MediaValue fields. `file`
 * is kept only for an item the caller hands in (`keepFile`); one from the wire never has it.
 */
function parseMedia(type: string, value: unknown, keepFile: boolean): MediaValue {
	if (!isPlainObject(value)) {
		throw itemError(type, 'value must be an object');
	}
	const media: MediaValue = { mimeType: requireText(type, value, 'mimeType') };
	for (const key of ['path', 'url', 'urlExpires', 'data'] as const) {
		const field = value[key];
		if (field === undefined || field === null) continue;
		if (typeof field !== 'string') {
			throw itemError(type, `${key} must be a string`);
		}
		media[key] = field;
	}
	if (keepFile && value.file !== undefined && value.file !== null) {
		// A string is refused here, where the item is added: it is never read as a local path
		media.file = checkLocalFile(value.file);
	}
	if (media.path === undefined && media.url === undefined && media.data === undefined && media.file === undefined) {
		throw new Error('a media item needs a path, a url, data or a file');
	}
	return media;
}

/** The item as it goes on the wire: a media value without its local `file`. */
function wireItem(item: Item): Item {
	if (!isMediaItem(item) || item.value.file === undefined) {
		return item;
	}
	const value: MediaValue = { ...item.value };
	delete value.file;
	return { ...item, value };
}

/**
 * Validate one item from its wire form, as the Python SDK's `parse_item` does.
 *
 * Returns a new item holding only the fields of its type; an `UnknownItem` for a type this
 * version does not know. A `toolResult` without `isError` is read with `isError: false`.
 * A media value's `file` is ignored: a local file never comes from the wire.
 * Throws an Error naming the item type and the field when a known type's value is malformed.
 */
export function parseItem(raw: unknown): Item {
	return readItem(raw, false);
}

/** Validate one item a caller hands to `addItem` / `setItems`: as `parseItem`, but a media value keeps its `file`. */
function callerItem(raw: unknown): Item {
	return readItem(raw, true);
}

/** Validate one item; `keepFile` keeps a media value's local `file`. */
function readItem(raw: unknown, keepFile: boolean): Item {
	if (!isPlainObject(raw) || typeof raw.type !== 'string') {
		throw new Error('an item must be an object with a string type');
	}
	const { type, value } = raw;
	switch (type) {
		case 'text':
			if (typeof value !== 'string') {
				throw itemError(type, 'value must be a string');
			}
			return { type, value };
		case 'json':
			if (!isPlainObject(value) && !Array.isArray(value)) {
				throw itemError(type, 'value must be an object or a list');
			}
			return { type, value };
		case 'image':
		case 'audio':
		case 'video':
			return { type, value: parseMedia(type, value, keepFile) };
		case 'toolCall': {
			if (!isPlainObject(value)) {
				throw itemError(type, 'value must be an object');
			}
			const args = value.args;
			if (typeof args !== 'string' && !isPlainObject(args)) {
				throw itemError(type, 'args must be an object or a string');
			}
			return { type, value: { id: requireText(type, value, 'id'), name: requireText(type, value, 'name'), args } };
		}
		case 'toolResult': {
			if (!isPlainObject(value)) {
				throw itemError(type, 'value must be an object');
			}
			if (typeof value.content !== 'string') {
				throw itemError(type, 'content must be a string');
			}
			if (value.isError !== undefined && typeof value.isError !== 'boolean') {
				throw itemError(type, 'isError must be a boolean');
			}
			return { type, value: { callId: requireText(type, value, 'callId'), content: value.content, isError: value.isError ?? false } };
		}
		case 'reasoning': {
			if (!isPlainObject(value)) {
				throw itemError(type, 'value must be an object');
			}
			const reasoning: ReasoningValue = {};
			if (value.text !== undefined && value.text !== null) {
				if (typeof value.text !== 'string') {
					throw itemError(type, 'text must be a string');
				}
				reasoning.text = value.text;
			}
			if (value.state !== undefined && value.state !== null) {
				reasoning.state = value.state;
			}
			return { type, value: reasoning };
		}
		default:
			return { type, value: value === undefined ? null : value };
	}
}

/**
 * The text of a list of items: the text items joined. With no text item, the first JSON item
 * serialised, so a JSON answer reads as text as it always has. Every other item is skipped.
 */
function textOf(items: Item[]): string {
	const texts = items.filter(isTextItem).map((item) => item.value);
	if (texts.length > 0) {
		return texts.join('');
	}
	const json = items.find(isJsonItem);
	return json === undefined ? '' : JSON.stringify(json.value);
}

/**
 * The item type a content block of a type this version does not know becomes in `items()`. Not the
 * block's own type: that may name an item type (an `image` block is no image item).
 */
const UNKNOWN_BLOCK_ITEM = 'block';

/**
 * A turn-mode message's content as items, in its order. A block of a type this version does not
 * know is an UnknownItem of type `block` whose value is the block as it came.
 */
function messageItems(message: AssistantMessage): Item[] {
	const content = message.content;
	if (content === undefined) {
		return [];
	}
	if (typeof content === 'string') {
		return content ? [{ type: 'text', value: content }] : [];
	}
	const items: Item[] = [];
	for (const block of content) {
		if (isTextBlock(block)) {
			items.push({ type: 'text', value: block.text });
		} else if (isToolCallBlock(block)) {
			items.push({ type: 'toolCall', value: { id: block.id, name: block.name, args: block.args } });
		} else if (isReasoningBlock(block)) {
			const value: ReasoningValue = {};
			if (block.text) value.text = block.text;
			if (block.state !== undefined && block.state !== null) value.state = block.state;
			items.push({ type: 'reasoning', value });
		} else {
			items.push({ type: UNKNOWN_BLOCK_ITEM, value: { ...block } });
		}
	}
	return items;
}

/** The item types the prompt text cannot carry (see `Question.hasStructuredContent`). */
const STRUCTURED_ITEM_TYPES: readonly string[] = ['image', 'audio', 'video', 'toolCall', 'toolResult', 'reasoning'];
/** True for a list of `{ type, ... }` objects: the items of an Answer's dump, before each is read. */
function isItemList(value: unknown): value is Array<Record<string, unknown>> {
	return Array.isArray(value) && value.every((item) => isPlainObject(item) && typeof item.type === 'string');
}

/** What an answers entry that is neither form of this release is, for the refusal: the same words as the Python SDK. */
function foundOf(entry: unknown): string {
	if (typeof entry === 'string') return 'a string';
	if (Array.isArray(entry)) return 'a list';
	if (entry === null) return 'null';
	if (typeof entry === 'number') return 'a number';
	if (typeof entry === 'boolean') return 'a boolean';
	if (isPlainObject(entry)) {
		return 'answer' in entry && 'expectJson' in entry ? 'an object whose answer is not a list of items' : 'an object with neither answer and expectJson nor a message object';
	}
	return `a ${typeof entry}`;
}

/** The refusal of an answers entry that is neither form this release writes (`Answer.fromEntry`). */
function notAnAnswer(entry: unknown): Error {
	return new Error(
		`not an answer of this release: an answers entry is an Answer (answer, a list of items, and expectJson) or a turn (a message object), and this one is ${foundOf(entry)}; an earlier version of RocketRide may have saved it`
	);
}

/** Read an Answer dump's stop reason, kept as it came when this version does not know it; throw if it is no string. */
function readStopReason(value: unknown): StopReason | undefined {
	if (value === undefined || value === null) {
		return undefined;
	}
	if (typeof value !== 'string') {
		throw new Error(`invalid stopReason: ${JSON.stringify(value)} (it must be a string)`);
	}
	return value;
}

/**
 * Read an Answer dump's error, or throw. Only the AnswerError fields are kept (other keys are
 * ignored); a `code` or `reason` this version does not know is kept as it came, as the Python SDK's
 * model keeps it.
 */
function readError(value: unknown): AnswerError | undefined {
	if (value === undefined || value === null) {
		return undefined;
	}
	if (!isPlainObject(value)) {
		throw new Error(`invalid error: ${JSON.stringify(value)} (it must be an object with a code and a message)`);
	}
	const { code, message, reason } = value;
	if (typeof code !== 'string') {
		throw new Error(`invalid error.code: ${JSON.stringify(code)} (it must be a string)`);
	}
	if (typeof message !== 'string') {
		throw new Error(`invalid error.message: ${JSON.stringify(message)} (it must be a string)`);
	}
	const error: AnswerError = { code, message };
	if (reason !== undefined && reason !== null) {
		if (typeof reason !== 'string') {
			throw new Error(`invalid error.reason: ${JSON.stringify(reason)} (it must be a string)`);
		}
		error.reason = reason;
	}
	return error;
}

/** Read an Answer dump's token counts, or throw. */
function readTokens(value: unknown): Record<string, unknown> | undefined {
	if (value === undefined || value === null) {
		return undefined;
	}
	if (!isPlainObject(value)) {
		throw new Error(`invalid tokens: ${JSON.stringify(value)} (it must be an object)`);
	}
	return value;
}

/** The content block types this version knows: an assistant turn holds the first three, a user turn text and tool_result. */
const ASSISTANT_BLOCK_TYPES: readonly string[] = ['text', 'tool_call', 'reasoning'];
const BLOCK_TYPES: readonly string[] = [...ASSISTANT_BLOCK_TYPES, 'tool_result'];

/** A content block's fields, or throw when it is no object with a string `type`. */
function blockFields(block: unknown): Record<string, unknown> & { type: string } {
	if (!isPlainObject(block)) {
		throw new Error('invalid message.content: each content block must be an object with a string type');
	}
	const { type } = block;
	if (typeof type !== 'string') {
		throw new Error('invalid message.content: each content block must be an object with a string type');
	}
	return { ...block, type };
}

/**
 * Read one content block of an assistant turn, or throw. A known block keeps only the fields this
 * version knows; a block of a type it does not know is kept as it came (an UnknownBlock), as the
 * Python SDK keeps it; a block only a user turn holds (`tool_result`) is refused.
 */
function readAssistantBlock(raw: unknown): TextBlock | ToolCallBlock | ReasoningBlock | UnknownBlock {
	const block = blockFields(raw);
	switch (block.type) {
		case 'text':
			if (typeof block.text !== 'string') {
				throw new Error('invalid message.content: a text block needs its text');
			}
			return { type: 'text', text: block.text };
		case 'tool_call': {
			const { id, name, args } = block;
			if (typeof id !== 'string' || id === '') {
				throw new Error('invalid message.content: a tool_call block needs a non-empty id');
			}
			if (typeof name !== 'string' || name === '') {
				throw new Error('invalid message.content: a tool_call block needs a non-empty name');
			}
			if (typeof args !== 'string' && !isPlainObject(args)) {
				throw new Error('invalid message.content: a tool_call block needs its args as an object or a string');
			}
			return { type: 'tool_call', id, name, args };
		}
		case 'reasoning': {
			if (block.text !== undefined && typeof block.text !== 'string') {
				throw new Error("invalid message.content: a reasoning block's text must be a string");
			}
			const reasoning: ReasoningBlock = { type: 'reasoning' };
			if (block.text !== undefined) reasoning.text = block.text;
			if (block.state !== undefined) reasoning.state = block.state;
			return reasoning;
		}
		default:
			if (BLOCK_TYPES.includes(block.type)) {
				throw new Error(`invalid message.content: a ${block.type} block does not belong in an assistant turn`);
			}
			return block;
	}
}

/** Read one content block of a user turn, or throw: a user turn holds text and tool_result blocks only, as in the Python SDK. */
function readUserBlock(raw: unknown): TextBlock | ToolResultBlock {
	const block = blockFields(raw);
	if (block.type === 'text') {
		if (typeof block.text !== 'string') {
			throw new Error('invalid message.content: a text block needs its text');
		}
		return { type: 'text', text: block.text };
	}
	if (block.type !== 'tool_result') {
		throw new Error(`invalid message.content: a user turn holds text and tool_result blocks, not ${JSON.stringify(block.type)}`);
	}
	const { callId, content, isError } = block;
	if (typeof callId !== 'string') {
		throw new Error('invalid message.content: a tool_result block needs its callId');
	}
	if (typeof content !== 'string') {
		throw new Error('invalid message.content: a tool_result block needs its content');
	}
	if (isError !== undefined && typeof isError !== 'boolean') {
		throw new Error('invalid message.content: a tool_result block isError must be a boolean');
	}
	return { type: 'tool_result', callId, content, isError: isError ?? false };
}

/**
 * Read an answer's assistant `message` by what this version knows, or throw. A key it does not
 * know is ignored (in the message and in each known block), and a content block of a type it does
 * not know is kept as it came. A `role` left out is `assistant`, as the Python model reads it; any
 * other role is refused. A message with no `content` is refused: protocol 2 always writes it.
 */
function readMessage(value: unknown): AssistantMessage {
	if (!isPlainObject(value)) {
		throw new Error(`invalid message: ${JSON.stringify(value)} (it must be an object)`);
	}
	const { role, content } = value;
	if (role !== undefined && role !== 'assistant') {
		throw new Error(`invalid message.role: ${JSON.stringify(role)} (an answer's message is the assistant's turn)`);
	}
	if (typeof content === 'string') {
		return { role: 'assistant', content };
	}
	if (!Array.isArray(content)) {
		throw new Error(`invalid message.content: ${JSON.stringify(content)} (it must be a string or a list of blocks)`);
	}
	return { role: 'assistant', content: content.map(readAssistantBlock) };
}

/**
 * Read a Question's `messages` from the wire, or throw, as the Python SDK's `Message` union reads
 * them: each needs its `role`; an assistant turn is read as an answer's `message` is, a user turn
 * holds text and tool_result blocks.
 */
function readMessages(value: unknown): Message[] {
	if (value === undefined || value === null) {
		return [];
	}
	if (!Array.isArray(value)) {
		throw new Error(`invalid messages: ${JSON.stringify(value)} (it must be a list)`);
	}
	return value.map((message): Message => {
		if (!isPlainObject(message) || (message.role !== 'user' && message.role !== 'assistant')) {
			throw new Error('invalid message: its role must be user or assistant');
		}
		if (message.role === 'assistant') {
			return readMessage(message);
		}
		const { content } = message;
		if (typeof content === 'string') {
			return { role: 'user', content };
		}
		if (!Array.isArray(content)) {
			throw new Error(`invalid message.content: ${JSON.stringify(content)} (it must be a string or a list of blocks)`);
		}
		return { role: 'user', content: content.map(readUserBlock) };
	});
}

/**
 * An Answer on the wire: what `Answer.toDict()` returns and the server writes under `answers`.
 * The same keys as the Python Answer's `model_dump()`.
 */
export interface AnswerDict {
	/** The items, in the model's order. */
	answer: Item[];
	expectJson?: boolean;
	stopReason?: StopReason;
	error?: AnswerError;
	tokens?: Record<string, unknown> | null;
	/** Set only for a turn-mode answer. */
	message?: AssistantMessage;
}

/**
 * Defines different types of questions and queries you can ask.
 */
export enum QuestionType {
	QUESTION = 'question',
	SEMANTIC = 'semantic',
	KEYWORD = 'keyword',
	GET = 'get',
	PROMPT = 'prompt',
}

/**
 * Represents a single message in a chat conversation history.
 */
export interface QuestionHistory {
	/** Who sent this message ('user', 'system', or 'assistant') */
	role: string;
	/**
	 * The message content: a string, or a list of items (text, media, tool calls and results,
	 * reasoning). A string is written into the prompt as text, as it always has been. Append an
	 * answer as `{ role: 'assistant', content: answer.items() }`.
	 */
	content: string | Item[];
}

/**
 * Provides specific instructions to guide the AI's response.
 */
export interface QuestionInstruction {
	/** Brief description of what this instruction is about */
	subtitle: string;
	/** Detailed guidance for the AI */
	instructions: string;
}

/**
 * Shows the AI an example of the kind of response you want.
 */
export interface QuestionExample {
	/** Example question or input */
	given: string;
	/** Example response you want for that input */
	result: string;
}

/**
 * Represents a single question with optional AI embeddings.
 */
export interface QuestionText {
	/** The actual question text */
	text: string;
	/** AI model used for creating embeddings (if any) */
	embedding_model?: string;
	/** Vector representation of the question (if any) */
	embedding?: number[];
}

/**
 * Handles AI responses from RocketRide chat operations.
 *
 * The content of an Answer is a list of items, in the order the model issued them: text, JSON,
 * images, audio, video, tool calls and reasoning. A text answer is one text item; a JSON answer
 * is one JSON item. `stopReason` says why the model stopped; `error` is set when the call failed,
 * and the Answer then has no content. Read one from a result with `Answer.fromResult` or
 * `Answer.fromEntry`, which read the two forms this release writes and refuse anything else.
 */
export class Answer {
	private answer: Item[] = [];
	private expectJson: boolean;
	/** Set only for a turn-mode Question: the model's turn. */
	message?: AssistantMessage;
	/**
	 * Why the model stopped. `tool_use` means `toolCalls` are waiting for results.
	 * Set to `end_turn` by `setAnswer`, `setItems` and `addItem` when the node set none.
	 */
	stopReason?: StopReason;
	/** Set when the call failed; the Answer then has no content. */
	error?: AnswerError;
	/** Token usage of the turn. */
	tokens?: Record<string, unknown>;

	constructor(expectJson = false) {
		this.expectJson = expectJson;
	}

	/**
	 * Read one entry under a result's `answers` key, in one of the two forms this release writes:
	 *
	 * - the items form, an Answer's dump: `{ answer: [items], expectJson, tokens, stopReason?, error? }`;
	 * - the turn form, for a turn-mode Question: `{ message, stopReason?, error?, tokens? }`;
	 *   `message` is set, and `items()` gives its content as items.
	 *
	 * An entry holding `answer` and `expectJson` is the items form, and its `answer` must be a list
	 * of `{ type, ... }` items (a `message` beside them is read too); otherwise an entry holding a
	 * `message` object is the turn form, which reads `message`, `stopReason`, `error` and `tokens`
	 * alone. Anything else is refused, naming what it is: a string, a list, any other object (the
	 * answers an earlier version wrote or saved). A key this version does not know is ignored
	 * (inside `error` and a known content block too), and a value it does not know is kept as it
	 * came: an item or a content block of an unknown type (an UnknownItem, an UnknownBlock sent back
	 * with the message), and a `stopReason`, `error.code` or `error.reason`. A value of the wrong kind
	 * (a `stopReason` that is no string, a block that is no object with a string `type`, a block an
	 * assistant turn does not hold) and a `message` with no content are refused; a `message` with
	 * no `role` is the assistant's.
	 * Throws if the entry is neither form, or an item or the message is malformed.
	 */
	static fromEntry(entry: unknown): Answer {
		if (isPlainObject(entry)) {
			if ('answer' in entry && 'expectJson' in entry) {
				const items = entry.answer;
				if (!isItemList(items)) {
					throw notAnAnswer(entry);
				}
				const answer = Answer.fromDump(entry, entry.expectJson === true);
				answer.answer = items.map(parseItem);
				return answer;
			}
			if (isPlainObject(entry.message)) {
				// The turn form reads its four keys alone: an `answer` beside them is ignored
				return Answer.fromDump(entry, false);
			}
		}
		throw notAnAnswer(entry);
	}

	/** An Answer with an entry's `message`, `stopReason`, `error` and `tokens`, each read by what this version knows. */
	private static fromDump(entry: Record<string, unknown>, expectJson: boolean): Answer {
		const answer = new Answer(expectJson);
		if (entry.message !== undefined && entry.message !== null) {
			answer.message = readMessage(entry.message);
		}
		answer.stopReason = readStopReason(entry.stopReason);
		answer.error = readError(entry.error);
		answer.tokens = readTokens(entry.tokens);
		return answer;
	}

	/**
	 * Read the answer a `client.chat()` call returned: the last entry under `key`, read with
	 * `fromEntry`. Throws if there is no entry, or as `fromEntry` does.
	 */
	static fromResult(result: PIPELINE_RESULT, key = 'answers'): Answer {
		const entries = (result[key] ?? []) as unknown[];
		const entry = entries[entries.length - 1];
		if (entry === undefined) {
			throw new Error(`no '${key}' entry in the result`);
		}
		return Answer.fromEntry(entry);
	}

	/**
	 * The calls in this answer, in the order the model made them: for a turn-mode answer the
	 * calls in `message`, otherwise the toolCall items as blocks. Empty when it made no calls.
	 */
	get toolCalls(): ToolCallBlock[] {
		if (this.message !== undefined) {
			const content = this.message.content;
			if (content === undefined || typeof content === 'string') {
				return [];
			}
			return content.filter(isToolCallBlock);
		}
		return this.answer.filter(isToolCallItem).map((item) => ({ type: 'tool_call', id: item.value.id, name: item.value.name, args: item.value.args }));
	}

	/**
	 * The answer's items, in the order the model issued them. For a turn-mode answer (`message`
	 * set), the message's content as items: text, toolCall and reasoning, and a block of a type
	 * this version does not know as an UnknownItem of type `block` holding the block as it came.
	 * Items of a type this version does not know are kept; skip them. The list is a copy.
	 */
	items(): Item[] {
		if (this.message !== undefined) {
			return messageItems(this.message);
		}
		return [...this.answer];
	}

	/** The image, audio and video items, in order. */
	media(): MediaItem[] {
		return this.items().filter(isMediaItem);
	}

	/**
	 * Set the answer's items, replacing any it had (used by the node that makes the answer).
	 * A turn answer's `message` is cleared: the items are its content now. `stopReason` becomes
	 * `end_turn` when it is not set yet. Throws if an item is malformed.
	 */
	setItems(items: Item[]): void {
		this.answer = items.map(callerItem);
		this.message = undefined;
		this.settleStopReason();
	}

	/**
	 * Append one item (used by the node that makes the answer). A turn answer's `message` becomes
	 * its items first, then is cleared, so the item follows the message's content. `stopReason`
	 * becomes `end_turn` when it is not set yet. Throws if the item is malformed, leaving the
	 * answer as it was.
	 */
	addItem(item: Item): void {
		const added = callerItem(item);
		if (this.message !== undefined) {
			this.answer = messageItems(this.message);
			this.message = undefined;
		}
		this.answer.push(added);
		this.settleStopReason();
	}

	/** Give an answer with content the stop reason of a complete reply, unless the node set one. */
	private settleStopReason(): void {
		if (this.stopReason === undefined) {
			this.stopReason = 'end_turn';
		}
	}

	/**
	 * The Answer on the wire: the same keys as the Python Answer's `model_dump()`. `message`,
	 * `stopReason` and `error` are left out when not set; `tokens` is null when not set.
	 */
	toDict(): AnswerDict {
		return {
			answer: this.answer.map(wireItem),
			expectJson: this.expectJson,
			tokens: this.tokens ?? null,
			...(this.message !== undefined ? { message: this.message } : {}),
			...(this.stopReason !== undefined ? { stopReason: this.stopReason } : {}),
			...(this.error !== undefined ? { error: this.error } : {}),
		};
	}

	/**
	 * Extract Python code from AI response.
	 */
	static parsePython(value: string): string {
		let offset = value.indexOf('```python');
		if (offset >= 0) {
			value = value.substring(offset + 9);
			offset = value.lastIndexOf('```');
			if (offset >= 0) {
				value = value.substring(0, offset);
			}
		}
		return value;
	}

	/**
	 * Set the AI response value (used internally by the system). The value becomes the answer's
	 * one item, replacing any it had. With `expectJson`, an object or a list (or a string holding
	 * one) becomes a JSON item; otherwise a string becomes a text item, and an object or a list a
	 * text item of its JSON. A turn answer's `message` is cleared. `stopReason` becomes `end_turn`
	 * when it is not set yet.
	 */
	setAnswer(value: string | object | unknown[]): void {
		if (this.expectJson) {
			let parsed: unknown = value;
			if (typeof value === 'string') {
				try {
					parsed = JSON.parse(value);
				} catch {
					throw new Error('Expected a JSON-compatible answer (object or array).');
				}
			}
			if (!isPlainObject(parsed) && !Array.isArray(parsed)) {
				throw new Error('Expected a JSON-compatible answer (object or array).');
			}
			this.answer = [{ type: 'json', value: parsed }];
		} else {
			if (typeof value === 'object' && value !== null) {
				this.answer = [{ type: 'text', value: JSON.stringify(value) }];
			} else if (typeof value === 'string') {
				this.answer = [{ type: 'text', value }];
			} else {
				throw new Error('Answer must be text, object, or array.');
			}
		}
		this.message = undefined;
		this.settleStopReason();
	}

	/**
	 * Get the response as plain text: the text items joined; with no text item, the JSON item
	 * serialised. For a turn, the text of `message`. Media, tool calls and reasoning are not text.
	 */
	getText(): string {
		if (this.message !== undefined) {
			const content = this.message.content;
			if (typeof content === 'string') {
				return content;
			}
			return content
				.filter(isTextBlock)
				.map((block) => block.text)
				.join('');
		}
		return textOf(this.answer);
	}

	/**
	 * Get the response as structured JSON data: the JSON item's value; else the text parsed as
	 * JSON; null when the answer has neither. Throws if the text is not valid JSON.
	 */
	getJson(): unknown {
		const json = this.answer.find(isJsonItem);
		if (json !== undefined) {
			return json.value;
		}
		if (!this.answer.some(isTextItem)) {
			return null;
		}
		try {
			return JSON.parse(this.getText());
		} catch {
			throw new Error('Answer is not in JSON format.');
		}
	}

	/**
	 * Check if this answer contains JSON data: it was made to be JSON (`expectJson`) or holds a
	 * JSON item.
	 */
	isJson(): boolean {
		return this.expectJson || this.answer.some(isJsonItem);
	}
}

/**
 * The items of one answer entry, in either form this release writes: the same as
 * `Answer.fromEntry(entry).items()`; see there for the forms read. Throws as `fromEntry` does.
 */
export function answerItems(entry: unknown): Item[] {
	return Answer.fromEntry(entry).items();
}

/**
 * Items with each run of consecutive text items joined into one text item, as the Python SDK's
 * `join_text_items` does: text split across items (markdown above all) then reads as one piece.
 * Every other item is kept as it is, in order, and ends the run before it; a run of one text item
 * is kept as it is. The list given is not changed. A caller that draws only some item types
 * filters them out first, so a skipped item does not split the text around it.
 */
export function joinTextItems(items: readonly Item[]): Item[] {
	const joined: Item[] = [];
	for (const item of items) {
		const last = joined[joined.length - 1];
		if (isTextItem(item) && last !== undefined && isTextItem(last)) {
			joined[joined.length - 1] = { type: 'text', value: last.value + item.value };
		} else {
			joined.push(item);
		}
	}
	return joined;
}

/** Every line break Python's `str.splitlines()` splits on, so a text splits into the same lines in both SDKs. */
const LINE_BREAK = /\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]/;

/**
 * The lines of an instruction as the system prompt writes them: the indentation every line
 * shares removed (as Python's `textwrap.dedent`, which counts spaces and tabs), blank lines
 * dropped, trailing space trimmed. A code example keeps its nesting.
 */
function instructionLines(text: string): string[] {
	const lines = text.split(LINE_BREAK);
	const indents = lines.filter((line) => /[^ \t]/.test(line)).map((line) => line.slice(0, line.length - line.replace(/^[ \t]+/, '').length));
	let margin = indents[0] ?? '';
	for (const indent of indents) {
		let shared = 0;
		while (shared < margin.length && shared < indent.length && margin[shared] === indent[shared]) shared++;
		margin = margin.slice(0, shared);
	}
	return lines.filter((line) => line.trim() !== '').map((line) => line.slice(margin.length).trimEnd());
}

/**
 * Main class for asking questions to RocketRide's AI system.
 */
export class Question {
	type: QuestionType = QuestionType.QUESTION;
	filter: DocFilter;
	expectJson = false;
	/**
	 * Set to true when this prompt will be sent again with only its context, documents,
	 * goals or questions changed (an agent loop). Providers that support prompt caching
	 * may then cache the unchanging start of the prompt. Providers without it ignore this.
	 */
	cachePrefix = false;
	role = '';
	instructions: QuestionInstruction[] = [];
	history: QuestionHistory[] = [];
	examples: QuestionExample[] = [];
	context: string[] = [];
	goals: string[] = [];
	documents: Doc[] = [];
	questions: QuestionText[] = [];
	/**
	 * The question's own content as items, in order: text with an image, audio or video. Text
	 * items are written into the prompt after the questions; media is sent beside the prompt.
	 */
	items: Item[] = [];
	/**
	 * The conversation, sent as real provider turns. Non-empty switches the Question to
	 * turn mode: the system prompt is role + instructions + examples, context, documents
	 * and goals are added to the last user message, and history, questions and
	 * expectJson are not allowed.
	 */
	messages: Message[] = [];
	/** Tools the model may call, with the conversation in `messages` or in `history`. */
	tools: Tool[] = [];
	/**
	 * How generated media comes back: `download` (stored in the caller's file storage; the
	 * default when unset) or `inline` (base64 in the answer, honoured only under 16 MiB).
	 * Sent only when set.
	 */
	mediaReturn?: MediaReturn;

	constructor(options: {
		type?: QuestionType;
		filter?: DocFilter;
		expectJson?: boolean;
		cachePrefix?: boolean;
		role?: string;
		mediaReturn?: MediaReturn;
	} = {}) {
		this.type = options.type || QuestionType.QUESTION;
		this.filter = options.filter || {
			fullTables: false,
			fullDocuments: false,
			offset: 0,
			limit: 25,
			useQuickRank: false,
			useGroupRank: false,
			followUpQuestions: 5,
			context: false
		};
		this.expectJson = options.expectJson || false;
		this.cachePrefix = options.cachePrefix || false;
		this.role = options.role || '';
		this.mediaReturn = readMediaReturn(options.mediaReturn);
	}

	/**
	 * Add a custom instruction to guide the AI's response.
	 */
	addInstruction(title: string, instruction: string): void {
		this.instructions.push({
			subtitle: title,
			instructions: instruction
		});
	}

	/**
	 * Add an example to show the AI the kind of response you want.
	 */
	addExample(given: string, result: string | object | unknown[]): void {
		const resultString = typeof result === 'object'
			? JSON.stringify(result)
			: String(result);

		this.examples.push({
			given,
			result: resultString
		});
	}

	/**
	 * Add context information to help the AI understand your question better.
	 */
	addContext(context: string | object | string[] | object[]): void {
		const contextItems = Array.isArray(context) ? context : [context];

		for (const item of contextItems) {
			if (typeof item === 'string') {
				this.context.push(item);
			} else if (typeof item === 'object') {
				this.context.push(String(item));
			} else {
				throw new Error(`Context item must be string or object, not ${typeof item}`);
			}
		}
	}

	/**
	 * Add a conversation history item for multi-turn chat.
	 */
	addHistory(item: QuestionHistory): void {
		this.history.push(item);
	}

	/**
	 * Add a high-level goal or objective for the AI to work towards.
	 */
	addGoal(goal: string): void {
		this.goals.push(goal);
	}

	/**
	 * Add a question to ask the AI.
	 */
	addQuestion(question: string): void {
		this.questions.push({ text: question });
	}

	/**
	 * Add an item to the question's own content: text, or an image, audio or video. Items are
	 * sent in the order they were added. Throws, leaving the Question as it was, if the item is
	 * malformed or the Question is in turn mode.
	 */
	addItem(item: Item): void {
		this.items.push(callerItem(item));
		const problem = this.turnConflict();
		if (problem !== undefined) {
			this.items.pop();
			throw new Error(problem);
		}
	}

	/**
	 * True when the question's items or a history entry hold something that is not text: an
	 * image, audio, video, tool call, tool result or reasoning item. `getPrompt()` writes only
	 * text, so such a question must be sent to the model as structured messages, not as the
	 * prompt text. Text and JSON items, string history entries and items of a type this version
	 * does not know do not count. `messages` (turn mode) and `tools` are not looked at.
	 */
	hasStructuredContent(): boolean {
		const lists = [this.items, ...this.history.map((entry) => (typeof entry.content === 'string' ? [] : entry.content))];
		return lists.some((items) => items.some((item) => STRUCTURED_ITEM_TYPES.includes(item.type)));
	}

	/**
	 * Append a message to the conversation, switching the Question to turn mode.
	 * Throws, leaving the Question as it was, if the Question uses a field turn mode does not allow.
	 */
	addMessage(message: Message): void {
		this.messages.push(message);
		const problem = this.turnConflict();
		if (problem !== undefined) {
			this.messages.pop();
			throw new Error(problem);
		}
	}

	/**
	 * Check the turn-mode rules. `fromDict` runs this; call it after editing fields by hand.
	 * Throws an Error naming the broken rule.
	 */
	checkTurn(): void {
		let problem = this.turnConflict();
		if (problem === undefined && this.messages.length > 0 && this.messages[this.messages.length - 1].role !== 'user') {
			problem = 'the last message must be a user message';
		}
		if (problem !== undefined) {
			throw new Error(problem);
		}
	}

	/** True when two tools share a name. */
	private toolsRepeat(): boolean {
		const names = this.tools.map((tool) => tool.name);
		return new Set(names).size !== names.length;
	}

	private turnConflict(): string | undefined {
		// Without messages, tools go with the conversation in history (items); only their names are checked
		if (this.messages.length === 0) {
			return this.toolsRepeat() ? 'tool names must be unique' : undefined;
		}
		if (this.history.length > 0) {
			return 'history cannot be used with messages';
		}
		if (this.questions.length > 0) {
			return 'questions cannot be used with messages';
		}
		if (this.expectJson) {
			return 'expectJson cannot be used with messages';
		}
		if (this.items.length > 0) {
			return 'items cannot be used with messages';
		}
		if (this.toolsRepeat()) {
			return 'tool names must be unique';
		}
		const calls = this.messages.flatMap((message) => (message.role === 'assistant' && typeof message.content !== 'string' ? message.content : []));
		if (calls.some((block) => isToolCallBlock(block) && (!block.id || !block.name))) {
			return 'a tool call needs a non-empty id and name';
		}
		for (let i = 0; i < this.messages.length; i++) {
			const msg = this.messages[i];
			if (msg.role !== 'user' || typeof msg.content === 'string') continue;
			const results = msg.content.filter((block): block is ToolResultBlock => block.type === 'tool_result');
			if (results.length === 0) continue;
			const prev = i > 0 ? this.messages[i - 1] : undefined;
			const callIds = new Set(prev?.role === 'assistant' && typeof prev.content !== 'string' ? prev.content.filter(isToolCallBlock).map((block) => block.id) : []);
			const seen = new Set<string>();
			for (const block of results) {
				if (!callIds.has(block.callId)) {
					return `tool result '${block.callId}' has no matching tool call in the preceding assistant message`;
				}
				if (seen.has(block.callId)) {
					return `tool call '${block.callId}' already has a result`;
				}
				seen.add(block.callId);
			}
		}
		return undefined;
	}

	/**
	 * Add the result of a tool call to the user message that answers it, opening that
	 * message after an assistant turn. Throws if no assistant turn before it made the call.
	 */
	addToolResult(callId: string, content: string, isError = false): void {
		const tail = this.messages[this.messages.length - 1];
		const asked = tail?.role === 'user' ? this.messages[this.messages.length - 2] : tail;
		const calls = asked?.role === 'assistant' && typeof asked.content !== 'string' ? asked.content : [];
		if (!calls.some((block) => isToolCallBlock(block) && block.id === callId)) {
			throw new Error(`no tool call '${callId}' in the last assistant message`);
		}
		if (tail !== asked && tail?.role === 'user' && typeof tail.content !== 'string' && tail.content.some((block) => block.type === 'tool_result' && block.callId === callId)) {
			throw new Error(`tool call '${callId}' already has a result`);
		}
		const result: ToolResultBlock = { type: 'tool_result', callId, content, isError };
		if (tail === asked) {
			this.messages.push({ role: 'user', content: [result] });
		} else if (tail.role === 'user') {
			tail.content = typeof tail.content === 'string' ? [{ type: 'text', text: tail.content }, result] : [...tail.content, result];
		}
	}

	/**
	 * Add specific documents for the AI to reference.
	 */
	addDocuments(documents: Doc | Doc[]): void {
		const docArray = Array.isArray(documents) ? documents : [documents];

		for (const item of docArray) {
			if (typeof item === 'string') {
				this.documents.push({
					type: 'Document',
					page_content: item,
					metadata: { objectId: '', chunkId: 0 }
				});
			} else {
				this.documents.push(item);
			}
		}
	}

	/**
	 * Generate the complete prompt text for the AI (used internally).
	 */
	getPrompt(hasPreviousJsonFailed = false): string {
		const crlf = '\r\n';
		let prompt = '';

		// Helper functions for formatting different sections
		let instructionId = 0;
		let hasOutputInstructions = false;

		const addPromptInstruction = (instruction: QuestionInstruction) => {
			if (!hasOutputInstructions) {
				prompt += '### Instructions:' + crlf;
				hasOutputInstructions = true;
			}
			prompt += `    ${instructionId + 1}) **${instruction.subtitle.trim()}**: ${instruction.instructions.trim()}` + crlf + crlf;
			instructionId++;
		};

		let exampleId = 0;

		const addPromptExample = (example: QuestionExample) => {
			const jsonBegin = this.expectJson ? '```json' + crlf : '';
			const jsonEnd = this.expectJson ? '```' + crlf : '';
			prompt += `    Example ${exampleId + 1}` + crlf;
			prompt += `        **Given**: ${example.given.trim()}` + crlf;
			prompt += `        **Expected output**: ${jsonBegin}${example.result.trim()}${jsonEnd}`;
			exampleId++;
		};

		let contextId = 0;
		let hasOutputContext = false;

		const addPromptContext = (context: string) => {
			if (!hasOutputContext) {
				prompt += '### Context:' + crlf;
				hasOutputContext = true;
			}
			prompt += `    ${contextId + 1}) ${context.trim()}` + crlf + crlf;
			contextId++;
		};

		let documentId = 0;
		let hasOutputDocuments = false;

		const addPromptDocument = (document: Doc) => {
			if (!hasOutputDocuments) {
				prompt += '### Documents:' + crlf;
				hasOutputDocuments = true;
			}
			const doc = document.page_content || '';
			prompt += `    Document ${documentId + 1}) Content: ${doc.trim()}` + crlf;
			documentId++;
		};

		// Add role if specified
		if (this.role) {
			prompt += this.role + crlf;
		}

		// Add default instruction if none provided
		if (this.instructions.length === 0) {
			addPromptInstruction({
				subtitle: 'Answer the following questions',
				instructions: 'Answer the following questions.'
			});
			if (this.documents.length > 0) {
				addPromptInstruction({
					subtitle: 'Documents',
					instructions: 'Use the provided documents as context for your answer.'
				});
			}
		}

		// Add all instructions
		for (const instruction of this.instructions) {
			addPromptInstruction(instruction);
		}

		// Add JSON formatting instructions if needed
		if (this.expectJson) {
			addPromptInstruction({
				subtitle: 'JSON Response Format',
				instructions: `
                    - Respond **only** with a fenced, valid JSON structure.
                    - Properly escape all quotes within content strings
                    - No additional text, comments, or explanations.
                    - Ensure your answer is strictly valid JSON format.
                    - Double check the JSON response to ensure it is valid.
                    - Enclose the json with \`\`\`\`json\` and \` \`\`\` \` tags.
                    `
			});

			if (hasPreviousJsonFailed) {
				addPromptInstruction({
					subtitle: 'CRITICAL',
					instructions: `
                        - Your previous response returned invalid JSON.
                        - Examine your JSON and ensure it is complete and follows the JSON standards.
                        `
				});
			}
		}

		// Add examples if provided
		if (this.examples.length > 0) {
			addPromptInstruction({
				subtitle: 'Examples',
				instructions: ''
			});
			for (const example of this.examples) {
				addPromptExample(example);
			}
		}

		// Add conversation history; an entry whose content is items is written as its text
		if (this.history.length > 0) {
			prompt += '### Conversation History:' + crlf;
			for (const item of this.history) {
				const content = typeof item.content === 'string' ? item.content : textOf(item.content);
				prompt += `    ${item.role}: ${content}` + crlf;
			}
		}

		// Add goals
		if (this.goals.length > 0) {
			prompt += '### Goal:' + crlf;
			this.goals.forEach((goal, index) => {
				prompt += `    ${index + 1}) ${goal.trim()}` + crlf;
			});
		}

		// Add questions
		if (this.questions.length > 0) {
			if (this.questions.length === 1) {
				prompt += this.questions[0].text + crlf;
			} else {
				this.questions.forEach((question, index) => {
					prompt += `Question ${index + 1}: ${question.text}${crlf}`;
				});
			}
		}

		// Add the question's own text items, as one line
		const itemsText = textOf(this.items);
		if (itemsText) {
			prompt += itemsText + crlf;
		}

		// Add context
		for (const context of this.context) {
			addPromptContext(context);
		}

		// Add documents
		for (const document of this.documents) {
			addPromptDocument(document);
		}

		return prompt;
	}

	/**
	 * The system prompt the engine sends the model: role, instructions and examples, or ''
	 * when the Question has none of the three. With `expectJson` the instructions start with
	 * the JSON response format, and with `hasPreviousJsonFailed` they add the repair
	 * instruction a reply that was not valid JSON is sent again with.
	 *
	 * The same text as the Python SDK's `getSystemPrompt`, with which the engine's prompt
	 * starts. `getPrompt()` above is this SDK's older rendering of its own, kept as it was.
	 */
	getSystemPrompt(hasPreviousJsonFailed = false): string {
		const crlf = '\r\n';
		const parts: string[] = [];
		if (this.role) {
			parts.push(this.role + crlf);
		}

		const instructions: QuestionInstruction[] = [];
		if (this.expectJson) {
			instructions.push({
				subtitle: 'JSON Response Format',
				instructions:
					'- Respond **only** with a fenced, valid JSON structure.\r\n' +
					'- Properly escape all quotes within content strings.\r\n' +
					'- No additional text, comments, or explanations.\r\n' +
					'- Ensure your answer is strictly valid JSON format.\r\n' +
					'- Double check the JSON response to ensure it is valid.\r\n' +
					'- Enclose the json with ```json and ``` tags.'
			});
			if (hasPreviousJsonFailed) {
				instructions.push({
					subtitle: 'CRITICAL',
					instructions: '- Your previous response returned invalid JSON.\r\n- Examine your JSON and ensure it is complete and follows the JSON standards.'
				});
			}
		}
		instructions.push(...this.instructions);
		if (instructions.length > 0) {
			const lines = ['### System Instructions:'];
			instructions.forEach((instruction, index) => {
				lines.push(`    ${index + 1}) **${instruction.subtitle.trim()}**:`);
				lines.push(...instructionLines(instruction.instructions).map((line) => `        ${line}`));
				lines.push('');
			});
			parts.push(lines.join(crlf));
		}

		if (this.examples.length > 0) {
			const jsonBegin = this.expectJson ? '```json' + crlf : '';
			const jsonEnd = this.expectJson ? crlf + '```' : '';
			const lines = ['### Examples:'];
			this.examples.forEach((example, index) => {
				lines.push(`    Example ${index + 1}`);
				lines.push(`        **Given**: ${example.given.trim()}`);
				lines.push(`        **Expected output**: ${jsonBegin}${example.result.trim()}${jsonEnd}`);
			});
			lines.push('');
			parts.push(lines.join(crlf));
		}
		return parts.join(crlf);
	}

	/**
	 * The material the question is asked about: its context, documents and goals, or '' when
	 * the Question has none of the three. The same text as the Python SDK's
	 * `getMaterialPrompt`, which the engine adds to the question's own user message.
	 */
	getMaterialPrompt(): string {
		const crlf = '\r\n';
		const parts: string[] = [];
		if (this.context.length > 0) {
			const lines = ['### Context:'];
			this.context.forEach((context, index) => {
				lines.push(`    ${index + 1}) ${context.trim()}`, '');
			});
			lines.push('');
			parts.push(lines.join(crlf));
		}
		if (this.documents.length > 0) {
			const lines = ['### Documents:'];
			this.documents.forEach((document, index) => {
				lines.push(`    Document ${index + 1}) Content: ${(document.page_content ?? '').trim()}`);
			});
			lines.push('');
			parts.push(lines.join(crlf));
		}
		if (this.goals.length > 0) {
			const lines = ['### Ultimate Goal:'];
			this.goals.forEach((goal, index) => {
				lines.push(`    ${index + 1}) ${goal.trim()}`);
			});
			lines.push('');
			parts.push(lines.join(crlf));
		}
		return parts.join(crlf);
	}

	/**
	 * Convert Question to dictionary for serialization.
	 */
	toDict(): Record<string, unknown> {
		return {
			type: this.type,
			filter: this.filter,
			expectJson: this.expectJson,
			cachePrefix: this.cachePrefix,
			role: this.role,
			instructions: this.instructions,
			// A media value's local file never goes on the wire
			history: this.history.map((entry) => (Array.isArray(entry.content) ? { ...entry, content: entry.content.map(wireItem) } : entry)),
			examples: this.examples,
			context: this.context,
			goals: this.goals,
			documents: this.documents,
			questions: this.questions,
			// Only when set, so a legacy Question's JSON stays as it was.
			...(this.items.length > 0 ? { items: this.items.map(wireItem) } : {}),
			...(this.messages.length > 0 ? { messages: this.messages } : {}),
			...(this.tools.length > 0 ? { tools: this.tools } : {}),
			...(this.mediaReturn !== undefined ? { mediaReturn: this.mediaReturn } : {}),
		};
	}

	/**
	 * Create Question from dictionary.
	 */
	static fromDict(data: Record<string, unknown>): Question {
		const question = new Question({
			type: data.type as QuestionType,
			filter: data.filter as DocFilter,
			expectJson: data.expectJson as boolean,
			cachePrefix: data.cachePrefix as boolean,
			mediaReturn: data.mediaReturn as MediaReturn | undefined,
			role: data.role as string
		});

		question.instructions = (data.instructions || []) as QuestionInstruction[];
		// A history entry whose content is items has each item checked; a string entry is as it was
		question.history = ((data.history || []) as QuestionHistory[]).map((entry) => (Array.isArray(entry.content) ? { ...entry, content: entry.content.map(parseItem) } : entry));
		question.examples = (data.examples || []) as QuestionExample[];
		question.context = (data.context || []) as string[];
		question.goals = (data.goals || []) as string[];
		question.documents = (data.documents || []) as Doc[];
		question.questions = (data.questions || []) as QuestionText[];
		question.items = ((data.items || []) as unknown[]).map(parseItem);
		// Each message is read and checked, as the Python SDK's Message union reads it
		question.messages = readMessages(data.messages);
		question.tools = (data.tools || []) as Tool[];
		question.checkTurn();

		return question;
	}
}
