// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The decision half of the sidebar's `.pipe` watcher: given what a watched
 * file contains and which project_ids the other files use, say what, if
 * anything, should happen to it.
 *
 * Kept free of `vscode`, timers and the logger so it can be asserted directly
 * (see pipeFileDecision.test.ts). SidebarProvider keeps the side effects:
 * reading, waiting, prompting and writing.
 *
 * Why this exists (issue #2466): the watcher used to rewrite files it should
 * not have touched. A file read while another program was still saving it
 * reads as empty and was replaced by a skeleton, and a "created" event for a
 * file the cache already knew (git clone, checkout, rename, worktree) counted
 * the file's own id as a duplicate and replaced it, reformatting the whole
 * file on the way. Every write the watcher makes now goes through here first.
 */

import { defaultStoreBlock, normalizePosixPath, PIPELINE_FORMAT_SCHEMA, pipeReadmeStub } from 'rocketride';

/** Which watcher event the text was read for. */
export type PipeFileEvent = 'created' | 'changed';

/** What the watcher knows at the moment it has to decide. */
export interface PipeFileDecisionInput {
	event: PipeFileEvent;
	/** Absolute path of the file the event is for. */
	filePath: string;
	/** The file's text as read from disk. */
	text: string;
	/**
	 * True on the second look at a file that first read as empty: the caller
	 * waited EMPTY_FILE_SETTLE_MS and read it again.
	 */
	settled?: boolean;
}

/** How long a file that read as empty gets to finish being written. */
export const EMPTY_FILE_SETTLE_MS = 500;

export type PipeFileDecision =
	/** Write nothing. `reason` is for the log line. */
	| { kind: 'leave'; reason: 'empty' | 'invalid-json' | 'not-a-pipeline' | 'id-ok' }
	/** Read as empty on create: wait, read again, decide again with `settled`. */
	| { kind: 'confirm-empty' }
	/** Still empty after settling: a genuinely new file, give it the skeleton. */
	| { kind: 'seed-empty' }
	/** A pipeline with no usable project_id: write one. */
	| { kind: 'assign-id' }
	/** The id carries a dot (an address, not a short id): tell the user, write nothing (B5). */
	| { kind: 'refuse-dotted'; projectId: string }
	/** A pipeline with an id but no store block (plan §9): write the default one. */
	| { kind: 'assign-store' };

/**
 * A pipeline's SHORT id: one dot-free address segment (plan §2.1, B5), the
 * grammar the server's address module enforces on every segment. It is the
 * grammar of the id INSIDE the file; the file itself may be named anything.
 */
export const SHORT_ID_PATTERN = /^[A-Za-z0-9_-]+$/;

/**
 * Decide what the watcher should do with one file.
 *
 * @param input The event, the file, its text and the cached files.
 */
export function decidePipeFile(input: PipeFileDecisionInput): PipeFileDecision {
	const { event, text, settled = false } = input;

	// An empty read is the dangerous case: it is what a file looks like while
	// another program is still writing it. A changed file is never seeded. A
	// created one is, but only once it has had time to settle and is still
	// empty, which is what a file made through "New File" looks like.
	if (text.trim() === '') {
		if (event !== 'created') return { kind: 'leave', reason: 'empty' };
		return settled ? { kind: 'seed-empty' } : { kind: 'confirm-empty' };
	}

	const parsed = pipeTarget(text);
	if (typeof parsed === 'string') return { kind: 'leave', reason: parsed };

	const projectId = projectIdOf(parsed.target);
	if (projectId === null) return { kind: 'assign-id' };
	// A dotted id is an ADDRESS (developerId.pipeId), never the short id a file
	// carries: the namespace is derived from the publisher, not typed (plan
	// §2.1). Refused, never rewritten: the user chose it and is told why.
	if (!SHORT_ID_PATTERN.test(projectId)) return { kind: 'refuse-dotted', projectId };

	// Two files carrying one id are the publisher's own pipeline (Rod,
	// 2026-11-16): the id is chosen by the author now, so the duplicate prompt
	// that guarded minted GUIDs is gone; the server resolves by address.
	// A saved pipe without a store block gets the default one (plan §9): the
	// block is implicit, every saved pipe is listable, the author fills it in
	// on PACKAGE.
	if (!isPlainObject(parsed.target.store)) return { kind: 'assign-store' };
	return { kind: 'leave', reason: 'id-ok' };
}

/**
 * The file's project_id: a string when it has a usable one, null when it is a
 * pipeline without one, undefined when the text is not a pipeline at all.
 */
export function readPipeProjectId(text: string): string | null | undefined {
	const parsed = pipeTarget(text);
	return typeof parsed === 'string' ? undefined : projectIdOf(parsed.target);
}

/** `"project_id": "<value>"` as it appears in the file text, in three groups. */
const PROJECT_ID_PROPERTY = /("project_id"\s*:\s*")([^"]*)(")/g;

/**
 * `text` with `projectId` as the pipeline's project_id, or undefined when the
 * text is not a pipeline.
 *
 * A file that already has a project_id keeps its formatting: only the value
 * is swapped. A file without one is re-serialised with the id added, which is
 * the previous behaviour and in practice only applies to files the extension
 * itself just wrote (New Pipeline seeds `{ components: [] }` with no id).
 */
export function withProjectId(text: string, projectId: string): string | undefined {
	const parsed = pipeTarget(text);
	if (typeof parsed === 'string') return undefined;

	const current = projectIdOf(parsed.target);
	if (current !== null) {
		// Swap in place only when the text has exactly one occurrence and it
		// carries the value we parsed. More than one (an id nested in some
		// component's config), or a lone occurrence that is not the target's
		// (an escaped key such as "project\u005fid"), and the safe path is
		// the re-serialisation below.
		const matches = [...text.matchAll(PROJECT_ID_PROPERTY)];
		if (matches.length === 1 && matches[0][2] === current) {
			const updated = text.replace(PROJECT_ID_PROPERTY, `$1${projectId}$3`);
			// A nested id can have the same value as an escaped pipeline id.
			// Confirm that the swap changed the pipeline's id, not that nested one.
			if (readPipeProjectId(updated) === projectId) return updated;
		}
	}

	parsed.target.project_id = projectId;
	return JSON.stringify(parsed.root, null, 2) + (text.endsWith('\n') ? '\n' : '');
}

/**
 * The text with the default store block added, re-serialised (the block is a
 * whole object, so there is no in-place swap to keep). Undefined when the text
 * is not a pipeline; unchanged when it already carries a block.
 */
export function withStoreBlock(text: string): string | undefined {
	const parsed = pipeTarget(text);
	if (typeof parsed === 'string') return undefined;
	if (isPlainObject(parsed.target.store)) return text;
	parsed.target.store = defaultStoreBlock();
	return JSON.stringify(parsed.root, null, 2) + (text.endsWith('\n') ? '\n' : '');
}

/**
 * The starter content a genuinely new, empty file receives: the format
 * marker, the minted id, the default store block (plan §9: every pipeline
 * carries one) and no components.
 */
export function emptyPipelineSkeleton(projectId: string): string {
	return JSON.stringify({ schema: PIPELINE_FORMAT_SCHEMA, project_id: projectId, store: defaultStoreBlock(), components: [] }, null, 2);
}

/**
 * The starter README that goes with the default store block: the block names
 * `./README.md`, and the file it names exists from the start. An author who
 * wants no README removes the path from the block and deletes the file.
 *
 * @param text The pipeline text as it was just written (with the default block).
 * @param fileStem The pipe file's name without `.pipe`: the README's title when the pipeline has no name yet.
 * @returns The README's path relative to the pipe's folder and its content, or undefined when the text is not a pipeline.
 */
export function starterReadme(text: string, fileStem: string): { relPath: string; content: string } | undefined {
	const parsed = pipeTarget(text);
	if (typeof parsed === 'string') return undefined;
	const relPath = normalizePosixPath(defaultStoreBlock().readme ?? '');
	if (!relPath) return undefined;
	const name = parsed.target.name;
	return { relPath, content: pipeReadmeStub(typeof name === 'string' && name.trim() ? name : fileStem) };
}

// --- internals ---------------------------------------------------------------

interface PipeTarget {
	/** The parsed document, written back whole when re-serialising. */
	root: Record<string, unknown>;
	/** The object that carries `components` and `project_id`. */
	target: Record<string, unknown>;
}

/** The pipeline object inside `text`, or the reason there is none. */
function pipeTarget(text: string): PipeTarget | 'invalid-json' | 'not-a-pipeline' {
	let root: unknown;
	try {
		root = JSON.parse(text);
	} catch {
		return 'invalid-json';
	}
	if (!isPlainObject(root)) return 'not-a-pipeline';
	// Both shapes the parser accepts: bare, or wrapped in { pipeline: ... }.
	const target = isPlainObject(root.pipeline) ? root.pipeline : root;
	if (!Array.isArray(target.components)) return 'not-a-pipeline';
	return { root, target };
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** The usable project_id on `target`, or null when there is none. */
function projectIdOf(target: Record<string, unknown>): string | null {
	const id = target.project_id;
	return typeof id === 'string' && id.trim() !== '' ? id : null;
}

