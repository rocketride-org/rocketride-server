// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A validate call the server refused, as the validation result an editor shows.
 *
 * The canvas and the node panel read a validate reply's `errors` and its
 * `credentials` entries; they never expect a rejected promise. A refusal -- a
 * pipeline saved without its format marker, a request the server could not
 * take -- answers its message as one pipeline-level error (no component id),
 * so the sentence shows where validation errors are shown, as text.
 *
 * A `TASK_AUTH_REQUIRED` refusal is read from its `missing` entries instead,
 * never as its raw sentence: each node whose connection cannot serve it
 * becomes that node's `credentials` entry (as a validation answers it), so
 * the node's sentence and its one button are drawn; a use that waits for its
 * owner's answer is that node's error, in its own sentence.
 *
 * Shell-free (it imports only `authRequired.ts`), as the extension host may load it.
 */

import type { CredentialBinding } from 'rocketride';

import { isAuthRequiredRefusal, isConsentReason, missingNodesOf, sentenceOf } from './authRequired';
import type { MissingEntry } from './authRequired';

/** One validation error: pipeline-level, or of one node. */
export interface IValidationRefusalError {
	message: string;
	/** The node it is about, when it is about one. */
	id?: string;
}

/** A node's connection entry, as a validation answers it, with the node's title when the server gave one. */
export type IRefusalBinding = CredentialBinding & { title?: string };

/** The validation result a refusal answers. */
export interface IValidationRefusal {
	errors: IValidationRefusalError[];
	warnings: never[];
	/** For a `TASK_AUTH_REQUIRED` refusal: each node whose connection cannot serve it. */
	credentials?: IRefusalBinding[];
}

/** The reasons a validation counts as `insufficient`: a connection was found and does not serve the node. */
const INSUFFICIENT: ReadonlySet<string> = new Set(['not_allowed', 'connection_mismatch']);

/**
 * One refusal entry as the node's validation entry.
 *
 * @param entry - The refusal's entry for the node.
 * @returns The entry a validation would have answered.
 */
function bindingOf(entry: MissingEntry): IRefusalBinding {
	const binding: IRefusalBinding = {
		node: entry.node,
		type: entry.type,
		label: entry.label,
		name: entry.name ?? null,
		status: INSUFFICIENT.has(entry.reason) ? 'insufficient' : 'unbound',
		reason: entry.reason as CredentialBinding['reason'],
		message: entry.text,
	};
	if (entry.level) binding.level = entry.level;
	if (entry.credentialId) binding.connection = { id: entry.credentialId, name: entry.name ?? '' };
	if (entry.title) binding.title = entry.title;
	return binding;
}

/**
 * The validation result for a validate call that was refused.
 *
 * @param err - What the call rejected with.
 * @returns For a `TASK_AUTH_REQUIRED` refusal that names its nodes, each
 *   node's connection entry and each waiting use as its node's error; else
 *   one pipeline-level error carrying the refusal's message, none when it
 *   carried no text.
 */
export function validationRefusal(err: unknown): IValidationRefusal {
	// Step 1: a refusal for the nodes' connections, read from its entries
	const entries = isAuthRequiredRefusal(err) ? missingNodesOf(err) : [];
	if (entries.length > 0) {
		const credentials = entries.filter((entry) => !isConsentReason(entry.reason)).map(bindingOf);
		const errors = entries.filter((entry) => isConsentReason(entry.reason)).map((entry) => ({ id: entry.node, message: sentenceOf(entry.text) }));
		return { errors, warnings: [], ...(credentials.length > 0 ? { credentials } : {}) };
	}

	// Step 2: any other refusal, its sentence as one pipeline-level error
	const message = err instanceof Error ? err.message : typeof err === 'string' ? err : '';
	return { errors: message.trim() ? [{ message }] : [], warnings: [] };
}

/**
 * Runs a validate call so it always resolves: its reply as given, or a
 * refusal's sentence as a pipeline-level error. A call that throws before it
 * returns a promise is a refusal too.
 *
 * @param call - The validate call.
 * @returns The reply, or the refusal's result.
 */
export async function validatedOrRefusal<T>(call: () => Promise<T>): Promise<T | IValidationRefusal> {
	try {
		return await call();
	} catch (err) {
		return validationRefusal(err);
	}
}

/** The one client method the editor's validate uses. */
export interface IValidateClient {
	validate(args: { pipeline: Record<string, unknown> }): Promise<unknown>;
}

/**
 * The editor frame's validate: on the connected client, a clean result with
 * none, and never a rejection (see {@link validatedOrRefusal}).
 *
 * @param client - The connected client, or none.
 * @param pipeline - The pipeline (or single-component payload) to validate.
 * @returns The reply, a clean result, or the refusal's result.
 */
export function validateOnClient(client: IValidateClient | null | undefined, pipeline: Record<string, unknown>): Promise<unknown> {
	if (!client) return Promise.resolve({ errors: [], warnings: [] });
	return validatedOrRefusal(() => client.validate({ pipeline }));
}

/** A whole-pipeline validation, as the canvas draws it. */
export interface IPipelineErrors {
	/** The errors about the pipeline itself (a refusal's sentence among them): shown over the canvas. */
	pipeline: string[];
	/** Each node's errors, by node id: shown on its gear. */
	nodes: Record<string, string[]>;
}

/** No errors: one value, so a clean result does not redraw the canvas. */
export const NO_PIPELINE_ERRORS: IPipelineErrors = { pipeline: [], nodes: {} };

/**
 * A whole-pipeline validate reply (or a refusal's result), split into the
 * pipeline's errors and each node's.
 *
 * @param reply - The reply, its errors at the top or under `data`, or an `error`.
 * @returns The errors; {@link NO_PIPELINE_ERRORS} when there are none.
 */
export function pipelineErrorsOf(reply: unknown): IPipelineErrors {
	const response = (reply ?? {}) as { error?: { message?: unknown }; errors?: unknown; data?: { errors?: unknown } };
	const list = Array.isArray(response.errors) ? response.errors : Array.isArray(response.data?.errors) ? response.data!.errors : [];
	const pipeline: string[] = [];
	const nodes: Record<string, string[]> = {};
	if (typeof response.error?.message === 'string' && response.error.message.trim()) pipeline.push(response.error.message);
	for (const entry of list as Array<{ id?: unknown; message?: unknown } | null>) {
		const message = typeof entry?.message === 'string' ? entry.message : '';
		if (!message.trim()) continue;
		if (typeof entry?.id === 'string' && entry.id) (nodes[entry.id] ??= []).push(message);
		else pipeline.push(message);
	}
	return pipeline.length === 0 && Object.keys(nodes).length === 0 ? NO_PIPELINE_ERRORS : { pipeline, nodes };
}
